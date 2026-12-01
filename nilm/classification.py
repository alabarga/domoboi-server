"""
Clasificación de sesiones de uso (nilm.detection.group_cycles) con Gemini.

La Gemini Decisions API responde preguntas `choice` sobre un
`state` JSON. Por cada sesión se envía un descriptor agregado (nunca
Measurements sueltas) y una pregunta con los electrodomésticos candidatos:
los declarados en la ubicación (Appliance) o, si no hay ninguno, todos;
filtrados por tipo de carga (FP) y por la potencia que el medidor puede ver.

Ver docs/clasificacion_eventos.md.
"""
import json
import time

import requests
from django.utils import timezone

# Firmas por tipo de Event.APPLIANCE_TYPES. pf: clases de FP compatibles
# (None = cualquiera). Rangos de ΔP en W; candidates() aplica ±50 %.
SIGNATURES = {
    'FRIDGE': dict(min_w=50, max_w=250, pf={'motor/electrónica'},
                   desc='Nevera o congelador: 50–250 W, ciclos de 5–90 min repetidos todo el día y también de madrugada '
                        '(~25 % de los ciclos entre 00 y 06 h, patron "continuo 24 h"). Una carga que nunca '
                        'aparece de madrugada no es la nevera.'),
    'COOKTOP': dict(min_w=1000, max_w=2500, pf={'resistivo'},
                    desc='Vitrocerámica o inducción: 1–2,5 kW que se encienden y apagan cada 1–3 min durante 15–90 min, a la hora de comer o cenar.'),
    'HEATER': dict(min_w=500, max_w=2500, pf={'resistivo'},
                   desc='Estufa o radiador eléctrico: 0,5–2,5 kW, ciclos de termostato durante horas, por la mañana o la tarde-noche, más en invierno.'),
    'OVEN': dict(min_w=1500, max_w=3500, pf={'resistivo'},
                 desc='Horno: 1,5–3,5 kW, 20–120 min con ciclos de termostato, normalmente para comer o cenar.'),
    'KETTLE': dict(min_w=1000, max_w=3000, pf={'resistivo'},
                   desc='Hervidor (1,5–3 kW) o cafetera de cápsulas o de goteo (1–1,5 kW) durante 1–5 min, '
                        'sobre todo en el desayuno.'),
    'WATER_HEATER': dict(min_w=1200, max_w=2500, pf={'resistivo'},
                         desc='Termo eléctrico: 1,2–2,5 kW; calentamiento largo de 30–180 min tras la ducha o de madrugada, '
                              'y ciclos cortos de mantenimiento de 8–15 min que se repiten a cualquier hora, también de noche.'),
    'BRASERO': dict(min_w=150, max_w=900, pf={'resistivo'},
                    desc='Brasero eléctrico o mesa camilla: 150–900 W según la potencia elegida, ciclos de '
                         'termostato de 2–10 min repetidos durante horas mientras se está sentado, por la '
                         'tarde-noche; nunca de madrugada; más en invierno.'),
    'WASHING MACHINE': dict(min_w=200, max_w=2200, pf=None,
                            desc='Lavadora: calentamiento de 1,8–2,2 kW y motor de 200–500 W, ciclo de 45–150 min, normalmente por la mañana.'),
    'MICROWAVE': dict(min_w=800, max_w=1500, pf=None,
                      desc='Microondas: 0,8–1,5 kW durante 1–10 min, a la hora de las comidas.'),
    'IRON': dict(min_w=1000, max_w=2400, pf={'resistivo'},
                 desc='Plancha: 1–2,4 kW con ciclos cortos de termostato durante 10–60 min.'),
    'TV': dict(min_w=40, max_w=250, pf={'motor/electrónica'},
               desc='Televisión: 40–250 W estables durante 0,5–6 h seguidas (un solo ciclo largo), sobre todo '
                    'por la tarde y la noche; rara vez de madrugada (01–07 h).'),
    'LIGHTS': dict(min_w=10, max_w=300, pf=None,
                   desc='Luces: 10–300 W, encendidas al anochecer o en momentos puntuales de noche.'),
}
NAMES = {
    'FRIDGE': 'Nevera o congelador', 'COOKTOP': 'Vitrocerámica o inducción', 'HEATER': 'Estufa o radiador',
    'OVEN': 'Horno', 'KETTLE': 'Hervidor o cafetera', 'WATER_HEATER': 'Termo eléctrico',
    'BRASERO': 'Brasero o mesa camilla',
    'WASHING MACHINE': 'Lavadora', 'MICROWAVE': 'Microondas', 'IRON': 'Plancha', 'TV': 'Televisión',
    'LIGHTS': 'Luces',
}
EXTRA = {
    'OTHER': 'Otro aparato, varios a la vez, o ninguno de los anteriores encaja.',
    'NOISE': 'No es un uso real: ruido o transitorio del medidor.',
}

# Duración plausible de una sesión (min); None = sin límite. candidates()
# aplica margen ×0,5 / ×1,5: un "hervidor" de 11 min queda fuera.
DURATIONS = {
    'FRIDGE': (3, None), 'COOKTOP': (3, 120), 'HEATER': (10, None), 'OVEN': (15, 150),
    'KETTLE': (1, 6), 'WATER_HEATER': (8, 240), 'BRASERO': (20, None), 'WASHING MACHINE': (30, 180),
    'MICROWAVE': (1, 15), 'IRON': (5, 90), 'TV': (20, None), 'LIGHTS': (5, None),
}

# Ciclo (on_min) plausible. Ningún compresor de nevera funciona 4 h seguidas (domoboi-09 tiene
# ciclos nocturnos de 140 min); la tele es un solo encendido largo, no ciclos de 4 min.
MAX_ON_MIN = {'FRIDGE': 150}
MIN_ON_MIN = {'TV': 15}

BATCH_SIZE = 16  # máximo de preguntas por petición
WEEKDAYS = ['lun', 'mar', 'mié', 'jue', 'vie', 'sáb', 'dom']

ROUTINE = (
    'Persona mayor que vive sola, zona rural, horario español. Rutina esperada: '
    '01–06 h casi sin actividad; 07–09 h levantarse y desayunar; 09–13 h tareas '
    '(lavadora, plancha) o salir; 13–15 h comida principal; 15–17 h siesta o TV; '
    '17–21 h TV y luces al anochecer, estufa en invierno; 20–22 h cena ligera; '
    '22–24 h acostarse.'
)


GUIDE = (
    'Cada evento es un uso de un solo aparato: delta_w = potencia que añade, dur_min = duración '
    'de la sesión, ciclos = encendidos repetidos (termostato), on_min = duración típica de cada '
    'ciclo, duty = fracción del tiempo encendido, fp_tipo = tipo de carga (si fp_aprox es true, '
    'solo orientativo). Compara con state.firmas, la hora local (inicio) y la rutina esperada. '
    'state.cargas_recurrentes resume las cargas que se repiten en este medidor en los últimos 30 días '
    '(veces_dia, reparto_horario en % por franja, patron); si un evento lleva carga_recurrente, es un ciclo '
    'más de esa carga: decide mirando el patrón completo, no solo el ciclo suelto. Repetirse mucho '
    'no la convierte en la nevera: lo que la delata es el patron "continuo 24 h". Un aparato con '
    'resistencia tiene una sola potencia. clasificado_antes son etiquetas automáticas previas y '
    'pueden estar equivocadas: úsalas solo como indicio.'
)

# Una carga recurrente agrupa ciclos de ΔP parecido (±20 %) y duración parecida (×2).
LOAD_TOL_W = 0.2
LOAD_DUR_FACTOR = 2
# Pulsos de < 1 min (vitro, transitorios) no son una carga que describa la casa.
LOAD_MIN_ON_MIN = 1
# Una nevera reparte los ciclos por igual: ~25 % caen entre 00 y 06 h.
NIGHT_CONTINUOUS_PCT = 15
NIGHT_NEVER_PCT = 5
SLOTS = [(0, '00-06'), (6, '06-12'), (12, '12-18'), (18, '18-24')]


def _same_load(delta_w, on_min, ref):
    return (abs(delta_w - ref['delta_w']) <= LOAD_TOL_W * max(delta_w, ref['delta_w'])
            and ref['on_min'] / LOAD_DUR_FACTOR <= on_min <= ref['on_min'] * LOAD_DUR_FACTOR)


def pattern(slots):
    """Lectura del reparto horario: lo que distingue la nevera o el termo (siempre) de un uso humano."""
    night = slots['00-06']
    if night >= NIGHT_CONTINUOUS_PCT:
        return 'continuo 24 h'
    if night <= NIGHT_NEVER_PCT:
        return f"nunca de madrugada, sobre todo {max(slots, key=slots.get)} h"
    return 'mixto'


def recurring_loads(pairs, labels, days, top=8, min_count=5):
    """
    Cargas que se repiten en el medidor: los pares de pair_steps de los últimos
    días agrupados por ΔP y duración. labels: {inicio de sesión: etiqueta} de
    ClassifiedSession. Devuelve las `top` más frecuentes con ≥ min_count ciclos.
    """
    groups = []
    for p in pairs:
        if p['duration_min'] < LOAD_MIN_ON_MIN:
            continue
        g = next((g for g in groups if _same_load(p['delta_w'], p['duration_min'], g['ref'])), None)
        if g is None:
            groups.append({'ref': {'delta_w': p['delta_w'], 'on_min': p['duration_min']}, 'pairs': [p]})
        else:
            g['pairs'].append(p)
    groups = sorted((g for g in groups if len(g['pairs']) >= min_count), key=lambda g: -len(g['pairs']))[:top]
    out = []
    for i, g in enumerate(groups):
        ps = g['pairs']
        hours = [timezone.localtime(p['start']).hour for p in ps]
        seen = {}
        for p in ps:
            if p['start'] in labels:
                seen[labels[p['start']]] = seen.get(labels[p['start']], 0) + 1
        slots = {name: round(100 * sum(1 for h in hours if lo <= h < lo + 6) / len(hours)) for lo, name in SLOTS}
        out.append({
            'id': f'R{i + 1}',
            'delta_w': sorted(p['delta_w'] for p in ps)[len(ps) // 2],
            'on_min': sorted(p['duration_min'] for p in ps)[len(ps) // 2],
            'veces_dia': round(len(ps) / max(days, 1), 1),
            'reparto_horario': slots,
            'patron': pattern(slots),
            'clasificado_antes': dict(sorted(seen.items(), key=lambda kv: -kv[1])) or None,
        })
    return out


def match_load(session, loads):
    """id de la carga recurrente a la que pertenece la sesión (por ΔP y on_min), o None."""
    return next((r['id'] for r in loads if _same_load(session['delta_w'], session['on_min'], r)), None)


def candidates(session, declared, meter_max_w):
    """
    Tipos plausibles para una sesión. declared: tipos de Appliance de la
    ubicación (vacío = todos). Devuelve la lista sin OTHER/NOISE.
    """
    pool = [t for t in SIGNATURES if not declared or t in declared]
    delta = session['delta_w']
    trust_pf = session.get('pf_class') in ('resistivo', 'motor/electrónica') and not session.get('pf_approx')
    out = []
    for t in pool:
        sig = SIGNATURES[t]
        if meter_max_w and sig['min_w'] > meter_max_w:
            continue  # el medidor nunca ha visto tanta potencia (circuito parcial)
        if not (sig['min_w'] * 0.5 <= delta <= sig['max_w'] * 1.5):
            continue
        if trust_pf and sig['pf'] and session['pf_class'] not in sig['pf']:
            continue
        lo, hi = DURATIONS[t]
        dur = session.get('span_min')
        on = session.get('on_min')
        if on is not None and (on > MAX_ON_MIN.get(t, on) or on < MIN_ON_MIN.get(t, on)):
            continue
        if dur is not None and (dur < lo * 0.5 or (hi is not None and dur > hi * 1.5)):
            continue
        out.append(t)
    return out


def describe(session, qid, loads=()):
    """Descriptor compacto que recibe Gemini (sin datos personales). loads: recurring_loads()."""
    lt = timezone.localtime(session['start'])
    desc = {
        'id': qid,
        'inicio': f"{WEEKDAYS[lt.weekday()]} {lt:%H:%M}",
        'dur_min': session['span_min'],
        'delta_w': session['delta_w'],
        'ciclos': session['n_cycles'],
        'on_min': session['on_min'],
        'duty': session['duty'],
        'energia_wh': session['energy_wh'],
        'fp': session['pf'],
        'fp_tipo': session['pf_class'] or 'desconocido',
        'fp_aprox': session['pf_approx'],
    }
    load = match_load(session, loads)
    if load:
        desc['carga_recurrente'] = load
    return desc


def build_request(context, items):
    """
    context: dict con medidor/base/aparatos (sin nombre ni dirección).
    items: [(qid, descriptor, [tipos candidatos])], como mucho BATCH_SIZE.
    """
    assert len(items) <= BATCH_SIZE
    # Las firmas van una sola vez en state (se cobra por token de entrada);
    # cada criterio lleva solo el nombre.
    used = sorted({t for _, _, cands in items for t in cands})
    state = dict(context, rutina_esperada=ROUTINE, como_decidir=GUIDE,
                 firmas={t: SIGNATURES[t]['desc'] for t in used}, eventos=[d for _, d, _ in items])
    questions = {}
    for qid, _, cands in items:
        criteria = {t: f'{NAMES[t]} (firma en state.firmas.{t})' for t in cands}
        criteria.update(EXTRA)
        questions[qid] = {
            'type': 'choice',
            'instructions': f'¿Qué electrodoméstico produjo el evento {qid} de state.eventos? (ver state.como_decidir)',
            'criteria': criteria,
        }
    return {'state': state, 'questions': questions}


def _label_conf(answer, allowed):
    """(etiqueta, confianza) de una respuesta choice; el formato exacto no está documentado."""
    if isinstance(answer, str):
        return (answer, None) if answer in allowed else (None, None)
    if not isinstance(answer, dict):
        return None, None
    probs = next((answer[k] for k in ('probabilities', 'scores', 'distribution', 'criteria')
                  if isinstance(answer.get(k), dict)), None)
    if probs is None and answer and all(isinstance(v, (int, float)) for v in answer.values()):
        probs = answer  # {etiqueta: probabilidad}
    label = next((answer[k] for k in ('answer', 'choice', 'label', 'value', 'result')
                  if isinstance(answer.get(k), str)), None)
    if label is None and probs:
        label = max(probs, key=probs.get)
    # Formato real (nov-2026): {"type": "choice", "choice": "FRIDGE", "confidence": 0.42,
    # "probabilities": {"FRIDGE": 0.54, "OTHER": 0.41, ...}}. Se prefiere la confianza de la API.
    conf = next((float(answer[k]) for k in ('confidence', 'probability', 'p')
                 if isinstance(answer.get(k), (int, float))), None)
    if conf is None and probs and label in probs:
        conf = float(probs[label])
    return (label, conf) if label in allowed else (None, None)


def parse_answers(resp, body):
    """{qid: (etiqueta, confianza)} con solo etiquetas que estaban entre los criterios."""
    answers = resp.get('answers') or {}
    if isinstance(answers, list):  # [{id/question: qid, ...}]
        answers = {a.get('id') or a.get('question'): a for a in answers if isinstance(a, dict)}
    out = {}
    for qid, q in body['questions'].items():
        out[qid] = _label_conf(answers.get(qid), set(q['criteria']))
    return out


class ClassifierError(Exception):
    def __init__(self, msg, fatal=False):
        super().__init__(msg)
        self.fatal = fatal  # clave inválida o sin saldo: no tiene sentido seguir con otras ubicaciones


GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/decisions'
# Nivel gratuito de AI Studio: 200 peticiones/min (y 10.000/día). Las llamadas van en serie,
# así que basta con espaciarlas. ponytail: límite por proceso; dos detect_events a la vez
# (cron + backfill manual) podrían sumar el doble.
GEMINI_MIN_INTERVAL_S = 60 / 200
_gemini_last = 0.0


def _gemini_throttle():
    global _gemini_last
    wait = _gemini_last + GEMINI_MIN_INTERVAL_S - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _gemini_last = time.monotonic()


def call_gemini(body, api_key, model, http=requests, max_retries=3):
    """
    Gemini Decisions API (POST /v1beta/decisions): preguntas `choice`; responde
    answers con choice, probabilities y confidence calibrada.
    El state va como texto en `input`; las instrucciones lo citan como state.*.
    """
    payload = {'model': model, 'questions': body['questions'],
               'input': 'state = ' + json.dumps(body['state'], ensure_ascii=False)}
    for attempt in range(max_retries + 1):
        _gemini_throttle()
        try:
            r = http.post(GEMINI_URL, json=payload, headers={'x-goog-api-key': api_key}, timeout=120)
        except requests.RequestException as e:
            if attempt < max_retries:
                time.sleep(15 * (attempt + 1))
                continue
            raise ClassifierError(f'Gemini sin respuesta: {e}')
        if r.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code >= 400:
            # 400/404: clave, petición o modelo inválidos; se repetiría en todas las ubicaciones
            raise ClassifierError(f'Gemini {r.status_code}: {r.text[:300]}', fatal=r.status_code in (400, 401, 403, 404))
        return r.json()
    raise ClassifierError('Gemini: demasiados reintentos')
