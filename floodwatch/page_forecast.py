"""Page 1 · Corridor flood-potential forecast (executive)."""

import json
from urllib.parse import quote

import altair as alt
import geopandas as gpd
import pandas as pd
import pydeck as pdk
import streamlit as st

from . import ui_theme as T, verification_summary as VS
from .exposure import ACTIONS_EN, ACTIONS_PT, NODES
from .paths import FORECAST as FC, ROOT, SPATIAL, STUDY
from .rules import run_rules

CORRIDORS = ['116', '386', '290']
CORRIDOR_SHARE = 0.20
API_SINCE = '2026-11-04'  # first run with the API level (protocol log); earlier issuances carry only the EDI


def model_hit_rate():
    """Share of heavy-rain days (>= 20 mm) each model forecast correctly, mean of D+1..D+3 (forecast_skill.json)."""
    path = ROOT / 'data' / 'processed' / 'forecast_skill' / 'forecast_skill.json'
    if not path.exists():
        return {}
    r = json.loads(path.read_text(encoding='utf-8'))['primary']['by_model_lead']
    names = {'ECMWF IFS': 'ECMWF', 'GFS': 'GFS'}
    return {names.get(m, m): sum(r[m][n]['POD20'] for n in ('1', '2', '3')) / 3 for m in r}


VIEWS = {
    'consensus': 'Consensus',
    'ECMWF': 'ECMWF',
    'GFS': 'GFS',
    'ECMWF ENS': 'ECMWF ENS',
    'GEFS': 'GEFS',
    VS.MULTI: VS.MULTI,
}
DEFAULT_VIEW = 'consensus'  # selected when the page opens (and so in the PDF briefing); ?cen= picks another
CONSENSUS_HELP = (
    'Combinação dos modelos determinísticos ECMWF e GFS. O nível é o menor dos dois: só indica atenção ou alerta quando '
    'os dois modelos concordam. A chuva é a média dos dois. Por isso costuma ter menos alarmes falsos.',
    'Combination of the ECMWF and GFS deterministic models. The level is the lower of the two: it only shows Watch or '
    "Warning when both models agree. Rainfall is the mean of the two. That's why it usually has fewer false alarms.",
)
MULTI_HELP = (
    'Combinação de quatro sistemas com o mesmo peso: ECMWF, GFS, ECMWF ENS e GEFS. Para atenção e para alerta, ECMWF e '
    'GFS votam 1 se o seu nível chega lá (0 se não) e os ensembles votam com a sua probabilidade. O nível é o mais alto '
    'em que a média dos votos é pelo menos 0,5. A chuva é a média das quatro previsões. Exige pelo menos 3 sistemas com '
    'dados, por isso vai só até D+7.',
    'Combination of four systems with equal weight: ECMWF, GFS, ECMWF ENS and GEFS. For Watch and for Warning, ECMWF '
    'and GFS vote 1 if their level reaches it (0 otherwise) and the ensembles vote with their probability. The level is '
    'the highest one where the mean of the votes is at least 0.5. Rainfall is the mean of the four forecasts. It needs '
    'at least 3 systems with data, so it only reaches D+7.',
)
MODEL_HELP = {
    'Consensus': CONSENSUS_HELP,
    VS.MULTI: MULTI_HELP,
}  # '?' next to the name, on the card and in the selector


def view_options(has_ensemble):
    """Scenario value -> model name (the accuracy is on the cards below the selector). The ensembles and the
    multi-model consensus are offered only when this run published the ensemble probabilities."""
    views = [v for v in VIEWS if has_ensemble or VIEWS[v] not in VS.PROBABILISTIC]
    return {v: model_name(VIEWS[v]) for v in views}


def rule_skill(results, ix):
    """Out-of-sample skill of the operational rule (index + frozen 3-day trigger, second_trigger.json) or, if the
    trigger test has not been run, of the index alone (results.json). Returns (scores, with_trigger, 2025 descriptive)."""
    path = STUDY / 'second_trigger.json'
    if path.exists():
        g = json.loads(path.read_text(encoding='utf-8'))
        t25 = g.get('test_2025_descriptive', {}).get(ix, {}).get('with_P3')
        return g['designs']['LOYO'][ix]['with_P3'], True, t25
    return results['out_of_sample']['LOYO'][ix], False, None


def river_skill(ix, with_trigger):
    """Same rule scored against gauged river floods (river_validation.json): (scores, municipalities) or (None, None)."""
    path = STUDY / 'river_validation.json'
    if not path.exists():
        return None, None
    v = json.loads(path.read_text(encoding='utf-8'))
    return v['scores'].get(f'{ix}_bacia_rule' if with_trigger else f'{ix}_bacia'), v['municipalities']


def rule_text(thr, fv, ix):
    """'EDI ≥ 1.26 or 3-day rain ≥ 61 mm' (Watch condition) in the current language."""
    base = f'{ix} ≥ {fv(thr["attention"])}'
    if thr.get('trigger_p3_mm') is None:
        return base
    return base + T.tr(
        f' ou chuva de 3 dias ≥ {T.num(thr["trigger_p3_mm"], 0)} mm',
        f' or 3-day rain ≥ {T.num(thr["trigger_p3_mm"], 0)} mm',
    )


INDICES, DEFAULT_INDEX, INDEX_HELP = T.INDICES, T.DEFAULT_INDEX, T.INDEX_HELP  # shared with the study page
index_tag, asked_index = T.index_tag, T.asked_index


def index_labels():
    return {'EDI': 'EDI', 'API': 'API'}


def fmt_index(v, ix, refs=None):
    """EDI is dimensionless (2 decimals); the API is in mm (1 decimal).

    refs = {'attention': thr, 'alert': thr}: a value below a threshold that rounds to it (122.435 vs a 122.446 mm
    Warning, both '122,4') is flagged as just below it, so the number never contradicts the level shown next to it."""
    if pd.isna(v):
        return '–'
    d = 1 if ix == 'API' else 2
    s = f'{T.num(v, d)} mm' if ix == 'API' else T.num(v, d)
    for name, r in (refs or {}).items():
        if r is not None and v < r and round(v, d) >= round(r, d):
            s += (
                T.tr(' (logo abaixo do limiar de alerta)', ' (just below the Warning threshold)')
                if name == 'alert'
                else T.tr(' (logo abaixo do limiar de atenção)', ' (just below the Watch threshold)')
            )
    return s


def model_skill_section():
    """Which forecast model was more accurate (archived runs 2024-2026 vs MERGE observed rainfall)."""
    path = ROOT / 'data' / 'processed' / 'forecast_skill' / 'forecast_skill.json'
    if not path.exists():
        return
    r = json.loads(path.read_text(encoding='utf-8'))['primary']
    best = r['ranking'][0]
    other = [m for m in r['models'] if m != best][0]
    d = r['best_vs_others'][other]
    sus = r.get('suspect', {})
    p0, p1 = (pd.Timestamp(x) for x in r['period'])
    sig = r['best_is_significant']
    head = T.tr(
        f'Qual modelo acertou mais · {p0:%m/%Y}–{p1:%m/%Y}', f'Which model was more accurate · {p0:%b %Y}–{p1:%b %Y}'
    )
    st.markdown(f'<div class="section">{head}</div>', unsafe_allow_html=True)
    rows = ''
    for n in ['1', '2', '3', '4', '5']:
        cells = ''
        for m in r['models']:
            x = r['by_model_lead'][m][n]
            if n in sus.get(m, {}):
                cells += '<td class="muted">–*</td><td class="muted">–*</td><td class="muted">–*</td>'
                continue
            cells += (
                f'<td><b>{T.num(x["ETS20"], 2)}</b></td><td>{T.num(x["POD20"] * 100, 0)}%</td>'
                f'<td>{T.num(x["bias"] * 100 - 100, 0, True)}%</td>'
            )
        rows += f'<tr><td>D+{n}</td>{cells}</tr>'
    hdr = ''.join(f'<th colspan="3">{m}</th>' for m in r['models'])
    sub = ''.join(
        T.tr('<th>ETS</th><th>Detecção ≥20 mm</th><th>Viés</th>', '<th>ETS</th><th>Detection ≥20 mm</th><th>Bias</th>')
        for _ in r['models']
    )
    ev = r['event_days']
    # 3 decimals: means and difference must add up on screen (0,345 − 0,286 = 0,059)
    verdict = (
        T.tr(
            f'<b>{best}</b> acertou mais a chuva forte (≥ 20 mm/dia) de D+1 a D+3: ETS {T.num(r["primary"][best], 3)} '
            f'contra {T.num(r["primary"][other], 3)} do {other} (diferença {T.num(d["diff"], 3, True)}; IC95% '
            f'{T.num(d["CI95"][0], 3, True)} a {T.num(d["CI95"][1], 3, True)}).',
            f'<b>{best}</b> forecast heavy rain (≥ 20 mm/day) better from D+1 to D+3: ETS {T.num(r["primary"][best], 3)} '
            f'versus {T.num(r["primary"][other], 3)} for {other} (difference {T.num(d["diff"], 3, True)}; 95% CI '
            f'{T.num(d["CI95"][0], 3, True)} to {T.num(d["CI95"][1], 3, True)}).',
        )
        if sig
        else T.tr(
            f'Sem diferença comprovada entre {best} e {other} (diferença {T.num(d["diff"], 3, True)}; IC95% '
            f'{T.num(d["CI95"][0], 3, True)} a {T.num(d["CI95"][1], 3, True)}).',
            f'No proven difference between {best} and {other} (difference {T.num(d["diff"], 3, True)}; 95% CI '
            f'{T.num(d["CI95"][0], 3, True)} to {T.num(d["CI95"][1], 3, True)}).',
        )
    )
    e1b, e1o = ev[best]['1'], ev[other]['1']
    a, b = st.columns([1.25, 1])
    with a:
        st.markdown(
            f'<div class="card"><table class="t"><tr><th rowspan="2">{T.tr("Antecedência", "Lead")}</th>{hdr}</tr>'
            f'<tr>{sub}</tr>{rows}</table></div>',
            unsafe_allow_html=True,
        )
    with b:
        st.markdown(
            f'<div class="card"><p>{verdict}</p><p>'
            + T.tr(
                f'Nos dias com registro oficial de inundação, os dois subestimaram a chuva de 3 dias: o {best} previu '
                f'{T.num(e1b["fc3_over_obs3"] * 100, 0)}% da chuva observada e o {other}, {T.num(e1o["fc3_over_obs3"] * 100, 0)}% (D+1). '
                f'O {best} tem viés úmido no total, mas detecta mais os dias de chuva forte. '
                f'<b>Uso sugerido:</b> {best} como referência principal; o {other} como segunda opinião.',
                f'On days with an official flood record, both underestimated the 3-day rainfall: {best} forecast '
                f'{T.num(e1b["fc3_over_obs3"] * 100, 0)}% of the observed rain and {other} {T.num(e1o["fc3_over_obs3"] * 100, 0)}% (D+1). '
                f'{best} has a wet bias in totals but detects more heavy-rain days. '
                f'<b>Suggested use:</b> {best} as the main reference; {other} as a second opinion.',
            )
            + '</p>'
            + '<p class="note">'
            + T.tr(
                f'Rodadas arquivadas (Open-Meteo, rodadas anteriores) × chuva observada MERGE, {r["boxes"]} caixas de 0,5° sobre os corredores, '
                f'dia 12–12 UTC. ETS = escore equitativo de acerto (0 = sorte, 1 = perfeito). IC por bootstrap em blocos mensais. '
                f'Critério registrado antes dos resultados. ECMWF na saída aberta de 0,25°. *GFS D+5: série do arquivo incompleta, não interpretada. '
                f'Avalia a chuva prevista, não os níveis de inundação.',
                f'Archived runs (Open-Meteo previous runs) vs MERGE observed rainfall, {r["boxes"]} 0.5° boxes over the corridors, '
                f'12–12 UTC day. ETS = equitable threat score (0 = chance, 1 = perfect). CI from monthly block bootstrap. '
                f'Criterion registered before the results. ECMWF as the 0.25° open-data output. *GFS D+5: incomplete archive series, not interpreted. '
                f'This scores forecast rainfall, not flood levels.',
            )
            + '</p></div>',
            unsafe_allow_html=True,
        )


PROTOCOL_97 = (
    'https://github.com/valkiriaandrade/rs-corridor-flood-watch/blob/main/docs/protocol.md'
    '#97-ensemble-probabilities-prospective'
)
MODEL_COLOR = {
    'ECMWF': T.C['ECMWF'],
    'GFS': T.C['GFS'],
    'Consensus': '#0F1B2D',
    VS.MULTI: '#0E8A9A',
    'ECMWF ENS': '#6FA8DC',
    'GEFS': '#B59BD9',
}


def model_name(m):
    """Display name of a model in the current language."""
    if m == VS.MULTI:
        return T.tr('Consenso multimodelo', 'Multi-model consensus')
    return T.tr('Consenso', 'Consensus') if m == 'Consensus' else m


def option_mark_css(nth, help_):
    """'?' after option number `nth` of the model selector, with `help_` (PT, EN) on hover: the radio has no
    per-option tooltip, so the mark and the tooltip are drawn with CSS."""
    opt = f'.st-key-_view [role="radiogroup"] > div:nth-child({nth}) [data-testid="stMarkdownContainer"]'
    return (
        '<style>'
        f'{opt} {{ position:relative; }}'
        f'{opt} p::after {{ content:"?"; display:inline-block; width:13px; height:13px; margin-left:4px; '
        f'border:1px solid {T.C["muted"]}; border-radius:50%; font-size:.6rem; line-height:12px; text-align:center; '
        f'color:{T.C["muted"]}; vertical-align:1px; cursor:help; }}'
        f'{opt}:hover::after {{ content:"{T.tr(*help_)}"; position:absolute; top:calc(100% + 6px); left:0; '
        f'z-index:1000; width:320px; padding:8px 10px; background:{T.C["panel"]}; color:{T.C["text"]}; '
        f'border:1px solid {T.C["border"]}; border-radius:6px; box-shadow:0 2px 10px rgba(15,27,45,.18); '
        'font-size:.78rem; font-weight:400; line-height:1.35; white-space:normal; pointer-events:none; }'
        '</style>'
    )


def pct(x):
    return '–' if x is None else T.num(x * 100, 0) + '%'


@st.cache_data(show_spinner=False)
def load_daily(key):
    """Per verified day, model, lead and index (verification_daily.csv, written with each run); None if absent."""
    path = FC / 'verification_daily.csv'
    if not path.exists():
        return None
    d = pd.read_csv(path)
    return d if len(d) else None


@st.cache_data(show_spinner=False)
def load_ensemble(run_key):
    """This run's ensemble probabilities (ensemble_levels.csv in the run folder); None if the run has none."""
    run = ROOT / json.loads((FC / 'latest.json').read_text(encoding='utf-8'))['run']
    path = run / 'ensemble_levels.csv'
    if not path.exists():
        return None
    e = pd.read_csv(path, parse_dates=['date'], dtype={'codarea': str})
    return e if len(e) else None


def daily_key():
    path = FC / 'verification_daily.csv'
    return str(path.stat().st_mtime) if path.exists() else ''


@st.cache_data(show_spinner=False)
def load_off_cycle(key):
    """{ensemble: off-cycle issue days} from verification.json (`off_cycle`, written with each run); {} if absent."""
    path = FC / 'verification.json'
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding='utf-8')).get('off_cycle') or {}


def verification_key():
    path = FC / 'verification.json'
    return str(path.stat().st_mtime) if path.exists() else ''


def today_brasilia():
    return pd.Timestamp.now(tz='America/Sao_Paulo').tz_localize(None).normalize()


def off_cycle_text(model, off_cycle, today):
    """Card note while the 30-day window may still hold issue days whose ensemble (GEFS for the multi-model consensus)
    did not come from the issue day's 12 UTC run, as the deterministic models did; '' once the last such issue day
    + 30 days is past. 'Later … favours' only when every such run still in the window was a later one."""
    src = VS.OFF_CYCLE_NOTE.get(model)
    note = VS.off_cycle_note((off_cycle or {}).get(src), today) if src else None
    if not note:
        return ''
    until = dm(note['until'])
    if note['later']:
        return T.tr(
            f'Até {until}, parte dos dias usou um ciclo {src} mais recente que o dos outros modelos, o que favorece o {src}.',
            f'Until {until}, some days used a later {src} cycle than the other models, which favours {src}.',
        )
    return T.tr(
        f'Até {until}, parte dos dias usou um ciclo {src} diferente do dos outros modelos.',
        f'Until {until}, some days used a different {src} cycle from the other models.',
    )


@st.cache_data(show_spinner=False)
def accuracy_cached(key, ix, window):
    daily = load_daily(key)
    return None if daily is None else VS.accuracy(daily, ix, window)


# One vocabulary for the cards, the selector help, 'How we calculate', the detail table and the PDF briefing (PT, EN).
WINDOW_30D = ('Últimos 30 dias · previsões para 1 a 3 dias à frente', 'Last 30 days · forecasts 1 to 3 days ahead')
CSI_NAME = ('Acerto geral', 'Overall hit rate')
CSI_HELP = ('acertos ÷ (acertos + alarmes falsos + eventos perdidos)', 'hits ÷ (hits + false alarms + missed events)')
POD_NAME = ('Detectou', 'Detected')
POD_HELP = ('dos eventos observados, quantos foram previstos', 'of the observed events, how many were forecast')
FAR_NAME = ('Falsos', 'False')
FAR_HELP = ('dos alertas emitidos, quantos não se confirmaram', 'of the alerts issued, how many were not confirmed')


def hint(text):
    """Small circled '?' with `text` as its tooltip."""
    return (
        f'<span title="{text}" aria-label="{text}" style="display:inline-block;width:13px;height:13px;'
        f'border:1px solid {T.C["muted"]};border-radius:50%;font-size:.6rem;line-height:12px;text-align:center;'
        f'color:{T.C["muted"]};cursor:help;vertical-align:1px">?</span>'
    )


def csi_label(m, acc):
    """'ECMWF 72%' (overall hit rate, D+1..D+3, last 30 days) or 'GEFS ⏳' (still accumulating), for the PDF briefing."""
    x = (acc or {}).get('models', {}).get(m)
    if not x:  # no verified day yet (a new model, before its first verification): still accumulating
        return f'{model_name(m)} ⏳'
    p = x['pooled']
    if p['status'] == 'accumulating' or p['CSI'] is None:
        return f'{model_name(m)} ⏳'
    return f'{model_name(m)} {pct(p["CSI"])}'


def best_sentence(daily, ix, acc30):
    """One sentence naming the model with the best recent CSI at D+1..D+3, on the common period of all models when
    every model has enough days there; otherwise among the models with enough days in the last 30 days."""
    common = VS.accuracy(daily, ix, 'common')
    span = f'{dm(common["common_start"])}–{dm(common["end"])}'
    ndays = max((x['pooled']['days'] for x in common['models'].values()), default=0)
    if common['models'] and all(x['pooled']['status'] != 'accumulating' for x in common['models'].values()):
        b = VS.best_model(common)
        if b:
            x = common['models'][b]['pooled']
            return T.tr(
                f'No período comum aos seis modelos ({span}, {ndays} dias), o maior acerto geral nas previsões para 1 '
                f'a 3 dias à frente ({ix}) foi do <b>{model_name(b)}</b>: {pct(x["CSI"])} ({x["days"]} dias, {x["events"]} eventos).',
                f'Over the period common to all six models ({span}, {ndays} days), the best overall hit rate for forecasts 1 '
                f'to 3 days ahead ({ix}) was <b>{model_name(b)}</b>: {pct(x["CSI"])} ({x["days"]} days, {x["events"]} events).',
            )
    b = VS.best_model(acc30)
    lead = T.tr(
        f'O período comum aos seis modelos ({span}, {ndays} dias) ainda é curto demais para compará-los lado a lado '
        f'(mínimo de {VS.MIN_DAYS} dias). ',
        f'The period common to all six models ({span}, {ndays} days) is still too short to compare them side by '
        f'side (minimum {VS.MIN_DAYS} days). ',
    )
    if not b:
        return lead + T.tr('Nenhum modelo tem dias suficientes ainda.', 'No model has enough days yet.')
    x = acc30['models'][b]['pooled']
    return lead + T.tr(
        f'Nos últimos 30 dias, entre os modelos com pelo menos {VS.MIN_DAYS} dias verificados, o maior acerto '
        f'geral nas previsões para 1 a 3 dias à frente ({ix}) foi do <b>{model_name(b)}</b>: {pct(x["CSI"])} ({x["days"]} dias, '
        f'{x["events"]} eventos).',
        f'Over the last 30 days, among the models with at least {VS.MIN_DAYS} verified days, the best overall hit rate '
        f'for forecasts 1 to 3 days ahead ({ix}) was <b>{model_name(b)}</b>: {pct(x["CSI"])} ({x["days"]} days, {x["events"]} events).',
    )


def accuracy_table(acc):
    """One row per model and lead: overall hit rate (CSI), detected (POD), false (FAR), rain bias, mean rain error, n days and events."""
    tr = T.tr
    head = tr(
        '<tr><th>Modelo</th><th>Antec.</th><th>Acerto geral</th><th>Detectou</th><th>Falsos</th>'
        '<th>Viés da chuva</th><th>Erro médio da chuva</th><th>Dias · eventos</th></tr>',
        '<tr><th>Model</th><th>Lead</th><th>Overall hit rate</th><th>Detected</th><th>False</th>'
        '<th>Rain bias</th><th>Mean rain error</th><th>Days · events</th></tr>',
    )
    body, small = '', False
    for m, x in acc['models'].items():
        for k, n in enumerate(VS.LEADS):
            s = x['leads'][n]
            name = f'<td rowspan="{len(VS.LEADS)}"><b>{model_name(m)}</b></td>' if k == 0 else ''
            mark = '*' if s['status'] == 'small' else ''
            small |= bool(mark)
            count = f'{s["days"]}{mark} · {s["events"]}'
            if s['status'] == 'accumulating':
                since = tr(f'acumulando desde {dm(x["first"])}', f'accumulating since {dm(x["first"])}')
                cells = f'<td colspan="5" class="muted">{since}</td>'
            else:
                bias = '–' if s['bias'] is None else T.num((s['bias'] - 1) * 100, 0, True) + '%'
                mae = '–' if s['MAE'] is None else T.num(s['MAE'], 1) + ' mm'
                cells = (
                    f'<td><b>{pct(s["CSI"])}</b></td><td>{pct(s["POD"])}</td><td>{pct(s["FAR"])}</td>'
                    f'<td>{bias}</td><td>{mae}</td>'
                )
            body += f'<tr>{name}<td>D+{n}</td>{cells}<td>{count}</td></tr>'
    return f'<div style="overflow-x:auto"><table class="t">{head}{body}</table></div>', small


def trend_chart(daily, ix, window, provisional, highlight=None):
    """Daily overall hit rate per model (pooled D+1..D+3); the selected model in front, the others faded; provisional
    days shaded."""
    t = VS.trend(daily, ix, window).dropna(subset=['CSI'])
    if t.empty:
        return None
    sel = model_name(highlight) if highlight else None
    t = t.assign(dia=pd.to_datetime(t.date), modelo=t.model.map(model_name), pct=(t.CSI * 100).round(0))
    t['destaque'] = t.modelo == sel if sel else True
    names = [model_name(m) for m in VS.MODELS]
    line = (
        alt.Chart(t)
        .mark_line(point=True)
        .encode(
            x=alt.X('dia:T', title=None, axis=alt.Axis(format='%d/%m', labelColor=T.C['muted'])),
            y=alt.Y('pct:Q', title=T.tr('Acerto geral (%)', 'Overall hit rate (%)'), scale=alt.Scale(domain=[0, 100])),
            color=alt.Color(
                'modelo:N',
                scale=alt.Scale(domain=names, range=[MODEL_COLOR[m] for m in VS.MODELS]),
                legend=alt.Legend(orient='bottom', title=None),
            ),
            opacity=alt.condition(alt.datum.destaque, alt.value(1.0), alt.value(0.25)),
            strokeWidth=alt.condition(alt.datum.destaque, alt.value(3.0), alt.value(1.4)),
            order=alt.Order('destaque:N'),
            tooltip=[
                alt.Tooltip('modelo:N', title=T.tr('Modelo', 'Model')),
                alt.Tooltip('dia:T', title=T.tr('Dia', 'Day'), format='%d/%m/%Y'),
                alt.Tooltip('pct:Q', title=T.tr('Acerto geral (%)', 'Overall hit rate (%)')),
            ],
        )
    )
    layers = [line]
    if provisional:
        band = pd.DataFrame(
            {
                'd0': [pd.Timestamp(min(provisional)) - pd.Timedelta(hours=12)],
                'd1': [pd.Timestamp(max(provisional)) + pd.Timedelta(hours=12)],
            }
        )
        layers.insert(0, alt.Chart(band).mark_rect(color=T.C['panel2'], opacity=0.9).encode(x='d0:T', x2='d1:T'))
    return alt.layer(*layers).properties(height=230).configure_view(stroke=None).configure(background=T.C['panel'])


def sparkline(values, color, width=120, height=26):
    """Inline SVG line of the daily overall hit rate (0-100 %); empty when there are fewer than two points."""
    v = [x for x in values if x == x]
    if len(v) < 2:
        return ''
    step = width / (len(v) - 1)
    pts = ' '.join(f'{k * step:.1f},{height - 2 - x * (height - 4):.1f}' for k, x in enumerate(v))
    return (
        f'<svg width="100%" height="{height}" viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
        f'aria-hidden="true"><polyline points="{pts}" fill="none" stroke="{color}" stroke-width="1.6" '
        f'vector-effect="non-scaling-stroke"/></svg>'
    )


def accuracy_cards(daily, ix, acc30, selected, off_cycle=None, today=None):
    """Five compact cards under one line naming the window (last 30 days, D+1..D+3 pooled): the model, the overall hit
    rate (CSI) next to its name, detected (POD) and false (FAR) on one line, the daily sparkline and the verified days
    (* = small sample); on the ensemble and multi-model cards, a note while off-cycle issue days may be in the window
    (off_cycle_text; off_cycle = verification.json `off_cycle`, today = the date in Brasília by default)."""
    tr = T.tr
    today = today_brasilia() if today is None else today
    if daily is None or not acc30:
        st.info(
            tr(
                'A verificação diária por modelo ainda não foi publicada; ela aparece a partir da próxima rodada.',
                'The daily verification by model has not been published yet; it appears from the next run.',
            )
        )
        return
    st.markdown(
        f'<div class="note" style="font-size:.78rem;margin:0 0 4px 2px">{tr(*WINDOW_30D)} · {index_tag(ix)}</div>',
        unsafe_allow_html=True,
    )
    trend = VS.trend(daily, ix, '30d')
    cols = st.columns(len(acc30['models']))
    small_note = tr(
        f'Amostra pequena (menos de {VS.SMALL_DAYS} dias): os números ainda oscilam',
        f'Small sample (fewer than {VS.SMALL_DAYS} days): the numbers still move',
    )
    for col, (m, x) in zip(cols, acc30['models'].items()):
        p = x['pooled']
        sel = VIEWS.get(selected) == m
        help_mark = ' ' + hint(tr(*MODEL_HELP[m])) if m in MODEL_HELP else ''
        border = f'border:2px solid {MODEL_COLOR[m]};' if sel else ''
        events = tr(
            f'{p["days"]} dias verificados · {p["events"]} eventos', f'{p["days"]} verified days · {p["events"]} events'
        )
        if p['status'] == 'accumulating' or p['CSI'] is None:
            since = tr(f'acumulando desde {dm(x["first"])}', f'accumulating since {dm(x["first"])}')
            score = (
                f'<span style="font-size:1.25rem;font-weight:700">⏳</span>'
                f'<span style="font-size:.74rem;color:{T.C["text"]}">{since}</span>'
            )
            pod_far, spark, days = '', '', tr(f'{p["days"]} dias', f'{p["days"]} days')
        else:
            score = (
                f'<span style="font-size:1.25rem;font-weight:700;color:{T.C["text"]}">{pct(p["CSI"])}</span>'
                f'<span style="font-size:.74rem;color:{T.C["text"]}">{tr(*CSI_NAME)} {hint(tr(*CSI_HELP))}</span>'
            )
            pod_far = (
                f'<div style="font-size:.74rem;line-height:1.3;color:{T.C["text"]}">'
                f'<span title="{tr(*POD_HELP)}" style="cursor:help">{tr(*POD_NAME)} <b>{pct(p["POD"])}</b></span>'
                f' · <span title="{tr(*FAR_HELP)}" style="cursor:help">{tr(*FAR_NAME)} <b>{pct(p["FAR"])}</b></span>'
                f'</div>'
            )
            s = trend[trend.model == m].sort_values('date')
            spark = sparkline((s.CSI.fillna(float('nan'))).tolist(), MODEL_COLOR[m])
            days = tr(f'{p["days"]} dias', f'{p["days"]} days')
            if p['status'] == 'small':
                days += '*'
                events += f'. * {small_note}.'
        cycle_note = off_cycle_text(m, off_cycle, today)
        if cycle_note:
            cycle_note = f'<div class="note" style="font-size:.68rem;line-height:1.2;margin-top:2px">{cycle_note}</div>'
        col.markdown(
            f'<div class="card" style="padding:8px 10px;margin-bottom:6px;{border}">'
            f'<div style="font-weight:600;color:{T.C["accent"]};font-size:.82rem">{model_name(m)}{help_mark}</div>'
            f'<div style="display:flex;align-items:baseline;gap:6px;flex-wrap:wrap">{score}</div>'
            f'{pod_far}{spark}'
            f'<div class="note" style="font-size:.68rem;line-height:1.2" title="{events}">{days}</div>'
            f'{cycle_note}</div>',
            unsafe_allow_html=True,
        )


def accuracy_notes(acc, daily):
    """'How we calculate': definitions, the ensemble rule, grids, sample notes and provisional days."""
    tr = T.tr
    ix = acc['index']
    span = (
        tr(f'de {dm(acc["start"])} a {dm(acc["end"])}', f'{dm(acc["start"])} to {dm(acc["end"])}')
        if acc['start']
        else tr(f'até {dm(acc["end"])}', f'to {dm(acc["end"])}')
    )
    covers = ' · '.join(f'{model_name(m)} {tr("desde", "since")} {dm(x["first"])}' for m, x in acc['models'].items())
    prov = sorted(daily.loc[daily.provisional.astype(bool), 'date'].unique())
    notes = [
        tr(
            f'<b>Acompanhamento contínuo</b>, {span}; arquivo de cada modelo: {covers}. Índice <b>{ix}</b> (o '
            f'selecionado). Todos os modelos são verificados do mesmo jeito: nível previsto × o mesmo nível calculado '
            f'depois com a chuva observada MERGE, nos mesmos dias, com a previsão mais recente emitida antes de cada dia.',
            f'<b>Continuous monitoring</b>, {span}; archive of each model: {covers}. <b>{ix}</b> index (the selected '
            f'one). Every model is verified the same way: forecast level vs the same level computed later with observed '
            f'MERGE rainfall, on the same days, with the latest forecast issued before each day.',
        ),
        tr(
            'Os cartões e o resumo em PDF usam os últimos 30 dias e as previsões para 1 a 3 dias à frente (D+1 a D+3 '
            'juntos); a tabela completa separa cada antecedência.',
            'The cards and the PDF briefing use the last 30 days and the forecasts 1 to 3 days ahead (D+1 to D+3 '
            'pooled); the full table shows each lead separately.',
        ),
        tr(
            f'Evento = município-dia em atenção ou alerta com a chuva observada. <b>{CSI_NAME[0]}</b> (CSI) = '
            f'{CSI_HELP[0]}; <b>{POD_NAME[0]}</b> = {POD_HELP[0]} (eventos previstos ÷ eventos); '
            f'<b>{FAR_NAME[0]}</b> = {FAR_HELP[0]} (alertas sem evento ÷ alertas); <b>viés da chuva</b> = chuva prevista ÷ observada − 1; '
            '<b>erro médio da chuva</b> = diferença absoluta média por município-dia; <b>Brier</b> (ensembles e consenso multimodelo) = erro '
            'quadrático médio da probabilidade (0 = perfeito).',
            f'Event = municipality-day at Watch or Warning with observed rainfall. <b>{CSI_NAME[1]}</b> (CSI) = '
            f'{CSI_HELP[1]}; <b>{POD_NAME[1]}</b> = {POD_HELP[1]} (forecast events ÷ events); '
            f'<b>{FAR_NAME[1]}</b> = {FAR_HELP[1]} (alerts without an event ÷ alerts); <b>rain bias</b> = forecast ÷ observed rain − 1; <b>mean rain error</b> '
            '= mean absolute difference per municipality-day; <b>Brier</b> (ensembles and multi-model consensus) = mean squared error of the '
            'probability (0 = perfect).',
        ),
        tr(
            f'Ensembles (ECMWF ENS, 50 membros, do ECMWF Open Data; 51 via Open-Meteo antes da troca de fonte; '
            f'GEFS, 31): nível = o mais alto atingido por pelo menos metade dos '
            f'membros (P ≥ {T.num(VS.ENSEMBLE_P, 1)}, regra fixa, não ajustada); chuva = média dos membros. Rodam na '
            f'grade de 0,5°; ECMWF e GFS, na de 0,25°. Consenso = menor nível entre ECMWF e GFS; chuva = média dos dois. '
            f'Isto é acompanhamento, não a avaliação registrada dos ensembles '
            f'(<a href="{PROTOCOL_97}" target="_blank">protocolo §9.7</a>, após um ano de arquivo).',
            f'Ensembles (ECMWF ENS, 50 members, from ECMWF Open Data; 51 via Open-Meteo before the source switch; '
            f'GEFS, 31): level = the highest level reached by at least half of the '
            f'members (P ≥ {T.num(VS.ENSEMBLE_P, 1)}, a fixed rule, not tuned); rain = member mean. They run on the '
            f'0.5° grid; ECMWF and GFS on 0.25°. Consensus = the lower level of ECMWF and GFS; rain = their mean. This '
            f'is monitoring, not the registered ensemble evaluation '
            f'(<a href="{PROTOCOL_97}" target="_blank">protocol §9.7</a>, after one year of archive).',
        ),
        tr(
            f'<b>Consenso multimodelo</b> (desde 25/11/2026, quando os dois ensembles começaram): os quatro sistemas '
            f'com o mesmo peso. Para atenção e para alerta, ECMWF e GFS votam 1 se o seu nível chega lá (0 se não) e '
            f'ECMWF ENS e GEFS votam com a sua probabilidade, no mesmo índice; P = média dos votos; nível = o mais alto '
            f'com P ≥ {T.num(VS.ENSEMBLE_P, 1)}; chuva = média das quatro previsões. Sistema sem valor num '
            f'município-dia fica de fora (média dos disponíveis, número registrado); são exigidos pelo menos '
            f'{VS.MIN_SYSTEMS}, por isso ele vai só até o horizonte dos ensembles (D+7). Regra fixa, não ajustada '
            f'(registro de decisões, 6/12/2026). O Consenso (ECMWF e GFS) continua igual e continua o primeiro; uma '
            f'comparação pré-registrada (30 dias de emissões após a entrada, API, D+1 a D+3) decide se o consenso '
            f'multimodelo passa a ser o primeiro.',
            f'<b>Multi-model consensus</b> (since 25 Nov 2026, when both ensembles started): the four systems with '
            f'equal weight. For Watch and for Warning, ECMWF and GFS vote 1 if their level reaches it (0 otherwise) and '
            f'ECMWF ENS and GEFS vote their probability, for the same index; P = mean of the votes; level = the highest '
            f'with P ≥ {T.num(VS.ENSEMBLE_P, 1)}; rain = mean of the four forecasts. A system with no value for a '
            f'municipality-day is left out (mean of the available ones, their number recorded); at least '
            f"{VS.MIN_SYSTEMS} are required, so it reaches only the ensembles' horizon (D+7). Fixed rule, not tuned "
            f'(decision log, 6 Dec 2026). The Consensus (ECMWF and GFS) is unchanged and stays first; a pre-registered '
            f'comparison (30 issue days after it goes live, API, D+1 to D+3) decides whether the multi-model consensus '
            f'becomes the first.',
        ),
        tr(
            f'* ao lado dos dias = amostra pequena (menos de {VS.SMALL_DAYS} dias): os números ainda oscilam. ⏳ = menos de {VS.MIN_DAYS} '
            f'dias verificados: o modelo aparece como "acumulando" e fica fora da comparação.',
            f'* next to the days = small sample (fewer than {VS.SMALL_DAYS} days): the numbers still move. ⏳ = fewer than {VS.MIN_DAYS} '
            f'verified days: the model shows as "accumulating" and is left out of the comparison.',
        ),
    ]
    if prov:
        days = ', '.join(dm(d) for d in prov)
        notes.append(
            tr(
                f'Dias provisórios ({days}, faixa cinza no gráfico): chuva observada MERGE preliminar, refinada nos '
                f'dias seguintes; os números desses dias ainda podem mudar.',
                f'Provisional days ({days}, grey band in the chart): preliminary MERGE observed rainfall, refined over '
                f'the following days; these days may still change.',
            )
        )
    return ''.join(f'<p class="note">{n}</p>' for n in notes)


def brier_table(acc):
    """Brier score of P(Watch) and P(Warning) for the ensembles and the multi-model consensus, by lead, in the selected
    window."""
    tr = T.tr
    rows = ''
    for m in VS.PROBABILISTIC:
        x = acc['models'].get(m)
        if not x:
            continue
        for n, s in x['leads'].items():
            if s['brier_watch'] is None:
                continue
            rows += (
                f'<tr><td>{model_name(m)}</td><td>D+{n}</td><td>{s["days"]}</td>'
                f'<td>{T.num(s["brier_watch"], 3)}</td><td>{T.num(s["brier_warning"], 3)}</td></tr>'
            )
    if not rows:
        return ''
    head = tr(
        '<tr><th>Modelo</th><th>Antec.</th><th>Dias</th><th>Brier P(atenção ou alerta)</th><th>Brier P(alerta)</th></tr>',
        '<tr><th>Model</th><th>Lead</th><th>Days</th><th>Brier P(Watch or Warning)</th><th>Brier P(Warning)</th></tr>',
    )
    return f'<div style="overflow-x:auto;margin-top:8px"><table class="t">{head}{rows}</table></div>'


def accuracy_detail(daily, ix, selected):
    """Model accuracy in detail: the daily chart with the selected model highlighted and the window selector; the full
    table, the method and the official records collapsed."""
    tr = T.tr
    st.markdown(
        '<div class="section">'
        + tr('Acerto dos modelos em detalhe', 'Model accuracy in detail')
        + f' · {index_tag(ix)}</div>',
        unsafe_allow_html=True,
    )
    if daily is None:
        st.caption(tr('Verificação diária ainda não publicada.', 'Daily verification not published yet.'))
        return
    p = VS.periods(daily)
    labels = {
        '30d': tr('Últimos 30 dias', 'Last 30 days'),
        'common': tr(
            f'Período comum ({dm(p["common_start"])}–{dm(p["end"])})',
            f'Common period ({dm(p["common_start"])}–{dm(p["end"])})',
        ),
        'all': tr('Desde o início de cada modelo', 'Since each model began'),
    }
    window = st.radio(
        tr('Janela', 'Window'),
        list(labels),
        format_func=labels.get,
        horizontal=True,
        key='_accwin',
        label_visibility='collapsed',
    )
    key = daily_key()
    acc = accuracy_cached(key, ix, window)
    acc30 = acc if window == '30d' else accuracy_cached(key, ix, '30d')
    st.markdown(f'<p>{best_sentence(daily, ix, acc30)}</p>', unsafe_allow_html=True)
    prov = sorted(daily.loc[daily.provisional.astype(bool), 'date'].unique())
    chart = trend_chart(daily, ix, window, prov, highlight=VIEWS.get(selected))
    if chart is not None:
        st.altair_chart(chart, width='stretch')
    with st.expander(tr('Tabela completa', 'Full table')):
        table, _ = accuracy_table(acc)
        st.markdown(f'{table}{brier_table(acc)}', unsafe_allow_html=True)
        model_skill_section()
    with st.expander(tr('Como calculamos', 'How we calculate')):
        st.markdown(accuracy_notes(acc, daily), unsafe_allow_html=True)
    with st.expander(tr('Último dia verificado', 'Last verified day')):
        last_day_section(ix)
    with st.expander(tr('Registros oficiais', 'Official records')):
        official_records_section(ix)


def last_day_section(ix):
    """The last verified day (data/processed/forecast/verification.json), for all six models: forecast vs observed
    rain, hits, false alarms and misses by name.

    'Observed' = the same index and rule computed later with MERGE rainfall; it verifies the forecast level,
    not the occurrence of a flood (official records are loaded when published)."""
    path = FC / 'verification.json'
    if not path.exists():
        return
    s = json.loads(path.read_text(encoding='utf-8'))
    lt = s.get('latest')
    if not lt:
        return
    tr = T.tr
    days = s['verified_days']
    order = lambda d: sorted(d, key=lambda m: VS.MODELS.index(m) if m in VS.MODELS else 99)
    runs = ' · '.join(
        f'{m} {pd.Timestamp(r).strftime(tr("%d/%m %H UTC", "%d %b %H UTC"))}' for m, r in lt['model_runs'].items() if r
    )
    st.markdown(
        '<div class="section">'
        + tr(f'Último dia verificado · {dm(lt["date"])}', f'Last verified day · {dm(lt["date"])}')
        + '</div>'
        + tr(
            f'<p class="note">Previsão das rodadas {runs} (D+{lt["lead_days"]}) comparada com a chuva MERGE observada; '
            f'acompanhamento contínuo desde {dm(days[0])}.</p>',
            f'<p class="note">Forecast of the {runs} runs (D+{lt["lead_days"]}) compared with observed MERGE rainfall; '
            f'continuous monitoring since {dm(days[0])}.</p>',
        ),
        unsafe_allow_html=True,
    )
    models = order(lt['models'])
    cols = st.columns(len(models))
    for col, model in zip(cols, models):
        last = lt['models'][model]
        c, rain = last.get(ix), last.get('rain')
        rows = []
        if rain:
            rows += [
                (
                    tr('Chuva média prevista × observada', 'Mean rain forecast vs observed'),
                    f'{T.num(rain["fc_mean"], 1)} × {T.num(rain["obs_mean"], 1)} mm',
                ),
                (
                    tr('Chuva forte (≥ 20 mm) detectada', 'Heavy rain (≥ 20 mm) detected'),
                    f'{rain["heavy_hits"]}/{rain["heavy_observed"]}',
                ),
            ]
        if c:
            rows += [
                (
                    tr('Atenção ou alerta: previstos × observados', 'Watch or Warning: forecast vs observed'),
                    f'{c["forecast_watch"]} × {c["observed_watch"]}',
                ),
                (
                    tr('Acertos · alarmes falsos · perdidos', 'Hits · false alarms · misses'),
                    f'{c["hits"]} · {c["false_alarms"]} · {c["misses"]}',
                ),
            ]
        names = ''
        if c and c.get('false_alarm_names'):
            names += f'<p class="note"><b>{tr("Alarme falso", "False alarm")}:</b> {T.esc(", ".join(c["false_alarm_names"]))}</p>'
        if c and c.get('false_alarm_reported'):
            names += (
                f'<p class="note"><b>{tr("…mas com inundação relatada", "…but with a reported flood")}:</b> '
                f'{T.esc(", ".join(c["false_alarm_reported"]))}</p>'
            )
        if c and c.get('missed'):
            names += f'<p class="note"><b>{tr("Perdidos", "Missed")}:</b> {T.esc(", ".join(c["missed"]))}</p>'
        col.markdown(
            f'<div class="card"><div class="section">{model_name(model)} · {ix}</div>'
            + T.detail_rows(rows)
            + names
            + '</div>',
            unsafe_allow_html=True,
        )


@st.cache_data(show_spinner=False)
def load_records(key):
    """official_records.json (S2iD records vs the rule and the forecasts), written with each run; None if absent."""
    path = FC / 'official_records.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None


def records_key():
    path = FC / 'official_records.json'
    return str(path.stat().st_mtime) if path.exists() else ''


def level_box(level, mark=''):
    """Small coloured square for a level (title = the level name); mark = e.g. 'EDI' under an API column."""
    if level is None:
        return '<span class="muted">–</span>'
    color = T.level_color(int(level))
    extra = f'<sup class="muted" style="font-size:.6rem">{mark}</sup>' if mark else ''
    return (
        f'<span title="{T.level_name(int(level))}" style="display:inline-block;width:11px;height:11px;'
        f'border-radius:2px;background:{color};vertical-align:middle;margin-right:2px"></span>{extra}'
    )


def official_records_section(ix):
    """Official S2iD records: what was registered, how late, the rule with observed rain, and what each model forecast."""
    tr = T.tr
    r = load_records(records_key())
    if not r:
        st.caption(
            tr(
                'O resumo dos registros oficiais ainda não foi publicado; ele aparece a partir da próxima rodada.',
                'The official-records summary has not been published yet; it appears from the next run.',
            )
        )
        return
    start, lag = r['archive_start'], r.get('lag_days_median')
    since = r['since_archive']
    head = [
        tr(
            f'<b>Desde {dm(start)} (início do arquivo de previsões): {since["rs"]} registros oficiais no RS, '
            f'{since["corridor"]} nos 86 municípios dos corredores.</b> Só os tipos de inundação usados no estudo '
            f'(COBRADE 12100, 12200, 12300, 13214); data do evento = a data no número do protocolo, não a do cadastro.',
            f'<b>Since {dm(start)} (start of the forecast archive): {since["rs"]} official records in RS, '
            f'{since["corridor"]} in the 86 corridor municipalities.</b> Only the flood types used in the study '
            f'(COBRADE 12100, 12200, 12300, 13214); event date = the date in the protocol number, not the registration '
            f'date.',
        )
    ]
    if lag is not None:
        head.append(
            tr(
                f'Os registros chegam em média (mediana) <b>{T.num(lag, 0)} dias depois do evento</b> neste export '
                f'(exportado em {dmy(r["export_date"])}): eventos a partir de {dm(r["recent_from"])} '
                f'<b>ainda podem ganhar registros</b>.',
                f'Records arrive a median of <b>{T.num(lag, 0)} days after the event</b> in this export (exported on '
                f'{dmy(r["export_date"])}): events from {dm(r["recent_from"])} on <b>may still receive records</b>.',
            )
        )
    obs = r['observed_rule'][ix]
    base = (r.get('observed_base_rate') or {}).get(ix) or {}
    vs_base = ('', '')
    if base.get('share') is not None:
        b0, b1 = r['observed_base_rate']['from'], r['observed_base_rate']['to']
        pct, k, n = T.num(base['share'] * 100, 0), T.num(base['at_watch'], 0), T.num(base['municipality_days'], 0)
        vs_base = (
            f' Para comparar: no mesmo período ({dm(b0)}–{dm(b1)}), a regra ficou em atenção ou alerta em '
            f'<b>{pct}% de todos os dias-município</b> dos corredores ({k} de {n}); uma regra que não distinguisse '
            f'nada pegaria mais ou menos essa proporção dos registros.',
            f' For comparison: over the same period ({dm(b0)}–{dm(b1)}), the rule was at Watch or Warning on '
            f'<b>{pct}% of all corridor municipality-days</b> ({k} of {n}); a rule that told nothing apart would catch '
            f'about that share of the records.',
        )
    head.append(
        tr(
            f'Com a chuva observada, a regra {ix} marcou atenção ou alerta em <b>{obs["at_watch"]} de {obs["records"]}</b> '
            f'registros oficiais dos corredores (últimos 60 dias de cadastro).' + vs_base[0],
            f'With observed rainfall, the {ix} rule was at Watch or Warning for <b>{obs["at_watch"]} of '
            f'{obs["records"]}</b> official corridor records (last 60 days of registrations).' + vs_base[1],
        )
    )
    outcome = ' · '.join(
        f'{model_name(m)} {x[ix]["hits"]}/{x[ix]["records"]}'
        for m, x in r['forecast_outcome'].items()
        if x[ix]['records']
    )
    if outcome:
        head.append(
            tr(
                f'Registros com previsão arquivada que a previsão pôs em atenção ou alerta ({ix}, previsão mais recente '
                f'antes do dia): {outcome}.',
                f'Records with an archived forecast that the forecast put at Watch or Warning ({ix}, latest forecast '
                f'before the day): {outcome}.',
            )
        )
    st.markdown(''.join(f'<p>{h}</p>' for h in head), unsafe_allow_html=True)

    # corridor records table
    models = [m for m in VS.MODELS if any(m in i['forecast'] for i in r['corridor'])]
    hdr = ''.join(f'<th>{model_name(m)}</th>' for m in models)
    body, used_edi = '', False
    for i in r['corridor']:
        o = i['observed']
        rain = f'{T.num(o["rain_mm"], 0)} · {T.num(o["P3"], 0)} mm' if o['rain_mm'] is not None else '–'
        cells = ''
        for m in models:
            f = i['forecast'].get(m)
            if not i['archived'] or not f:
                cells += f'<td class="muted">{tr("sem previsão arquivada", "no archived forecast")}</td>'
                continue
            boxes = ''
            for n in ('1', '2', '3'):
                c = f.get(n)
                if c is None:
                    boxes += level_box(None)
                elif c.get(ix) is None and ix == 'API' and c.get('EDI') is not None:
                    boxes += level_box(c['EDI'], 'EDI')  # issued before the API existed: EDI shown, not counted
                    used_edi = True
                else:
                    boxes += level_box(c.get(ix))
            res = i['outcome'].get(m, {}).get(ix)
            res_txt = {
                'hit': f'<b style="color:{T.C["normal"]}">{tr("acerto", "hit")}</b>',
                'missed': f'<b style="color:{T.C["warning"]}">{tr("perdido", "missed")}</b>',
            }.get(res, '<span class="muted">–</span>')
            prob = ''
            p = f[min(f, key=int)].get('p', {}).get(ix) if m in VS.PROBABILISTIC else None
            if p and p[0] is not None:
                prob = f'<br><span class="muted" style="font-size:.72rem">P {T.num(p[0] * 100, 0)}% / {T.num(p[1] * 100, 0)}%</span>'
            cells += f'<td style="white-space:nowrap">{boxes} {res_txt}{prob}</td>'
        tag = (
            f' <span class="muted" style="font-size:.72rem">({tr("registros ainda podem chegar", "records may still arrive")})</span>'
            if i['recent']
            else ''
        )
        body += (
            f'<tr><td style="white-space:nowrap">{dm(i["date"])}{tag}</td><td>{T.esc(i["nome"])} · BR-{T.esc(i["corridors"])}</td>'
            f'<td>{dm(i["registered"]) if i["registered"] else "–"}</td><td>{i["cobrade"]}</td><td>{rain}</td>'
            f'<td>{level_box(o["API"])} API · {level_box(o["EDI"])} EDI</td>{cells}</tr>'
        )
    if body:
        thead = tr(
            f'<tr><th>Evento</th><th>Município</th><th>Cadastro</th><th>COBRADE</th><th>Chuva do dia · 3 dias</th>'
            f'<th>Regra com chuva observada</th>{hdr}</tr>',
            f'<tr><th>Event</th><th>Municipality</th><th>Registered</th><th>COBRADE</th><th>Rain day · 3 days</th>'
            f'<th>Rule with observed rain</th>{hdr}</tr>',
        )
        st.markdown(
            f'<div class="section">{tr("Registros oficiais nos corredores", "Official records in the corridors")} · '
            f'{len(r["corridor"])}</div><div style="overflow-x:auto"><table class="t">{thead}{body}</table></div>',
            unsafe_allow_html=True,
        )
    notes = [
        tr(
            f'Quadrados = nível em D+1, D+2 e D+3 (verde Normal, amarelo atenção, vermelho alerta; passe o mouse para '
            f'ver o nome); <b>acerto</b>/<b>perdido</b> = a previsão mais recente antes do dia ({ix}) pôs ou não o '
            f'município em atenção ou alerta. Ensembles: P = probabilidade de atenção ou alerta / de alerta. Registros '
            f'anteriores a {dm(start)} não têm previsão arquivada, mas mostram o nível da regra com a chuva observada.',
            f'Squares = level at D+1, D+2 and D+3 (green Normal, amber Watch, red Warning; hover for the name); '
            f'<b>hit</b>/<b>missed</b> = whether the latest forecast before the day ({ix}) put the municipality at '
            f'Watch or Warning. Ensembles: P = probability of Watch or Warning / of Warning. Records before {dm(start)} '
            f'have no archived forecast, but show the level of the rule with observed rainfall.',
        )
    ]
    if used_edi:
        notes.append(
            tr(
                f'<sup>EDI</sup> Previsões emitidas antes de o API entrar em operação ({dmy(API_SINCE)}, 12 UTC) têm só '
                f'o EDI: o quadrado mostra o EDI e o caso fica fora das contagens do API.',
                f'<sup>EDI</sup> Forecasts issued before the API went into operation ({dmy(API_SINCE)}, 12 UTC) carry '
                f'only the EDI: the square shows the EDI and the case is left out of the API counts.',
            )
        )
    st.markdown(''.join(f'<p class="note">{n}</p>' for n in notes), unsafe_allow_html=True)

    # alarms without an official or preliminary record
    al = ' · '.join(
        f'{model_name(m)} {T.num(x[ix]["share"] * 100, 1)}% ({x[ix]["without_record"]}/{x[ix]["alarms"]})'
        for m, x in sorted(
            r['alarms_without_record'].items(), key=lambda kv: VS.MODELS.index(kv[0]) if kv[0] in VS.MODELS else 99
        )
        if ix in x
    )
    if al:
        st.markdown(
            '<p>'
            + tr(
                f'<b>Alarmes sem registro oficial</b> ({ix}, municípios-dia em atenção ou alerta desde {dm(start)} sem '
                f'registro oficial nem relato preliminar no mesmo município até um dia antes ou depois): {al}.',
                f'<b>Alarms without an official record</b> ({ix}, municipality-days at Watch or Warning since '
                f'{dm(start)} with no official record or preliminary report in the same municipality within one day): '
                f'{al}.',
            )
            + '</p><p class="note">'
            + tr(
                'A maioria dos alertas não deve virar um desastre registrado: o nível indica condição propícia, e só uma '
                'parte dos eventos vira registro no S2iD. Por isso este número é naturalmente alto e <b>não</b> é o '
                'mesmo que os alarmes falsos dos cartões, que comparam o nível previsto com o nível calculado com a '
                'chuva observada.',
                'Most alerts are not expected to produce a registered disaster: the level marks favourable conditions, '
                'and only some events become S2iD records. This number is therefore naturally high and is <b>not</b> '
                'the same as the false alarms in the cards, which compare the forecast level with the level computed '
                'from observed rainfall.',
            )
            + '</p>',
            unsafe_allow_html=True,
        )

    # statewide list (HTML details: Streamlit does not allow an expander inside an expander)
    rows = ''.join(
        f'<tr><td>{T.esc(x["municipio"])}</td><td>{dm(x["date"])}</td>'
        f'<td>{dm(x["registered"]) if x["registered"] else "–"}</td><td>{T.esc(x["cobrade_label"])}</td>'
        f'<td>{tr("sim", "yes") if x["in_corridor"] else tr("não", "no")}</td></tr>'
        for x in r['statewide']
    )
    period = r.get('registration_period') or ['', '']
    st.markdown(
        '<details class="card more"><summary>'
        + tr(
            f'Todos os registros do RS neste export ({len(r["statewide"])}, cadastro de {dm(period[0])} a {dm(period[1])})',
            f'All RS records in this export ({len(r["statewide"])}, registered {dm(period[0])} to {dm(period[1])})',
        )
        + '</summary><div style="overflow-x:auto"><table class="t">'
        + tr(
            '<tr><th>Município</th><th>Evento</th><th>Cadastro</th><th>COBRADE</th><th>Corredor</th></tr>',
            '<tr><th>Municipality</th><th>Event</th><th>Registered</th><th>COBRADE</th><th>Corridor</th></tr>',
        )
        + rows
        + '</table></div></details>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<p class="note">'
        + tr(
            f'Fonte: relatório público "Danos informados" do S2iD (RS, últimos 60 dias de cadastro, reconhecidos ou em '
            f'análise), exportado no Brasil cerca de uma vez por semana; última exportação: {dmy(r["export_date"])}. '
            f'Nenhum nível, limiar ou regra é alterado por esta seção.',
            f'Source: the public S2iD "Danos informados" report (RS, last 60 days of registrations, recognised or under '
            f'review), exported from Brazil about once a week; last export: {dmy(r["export_date"])}. No level, '
            f'threshold or rule is changed by this section.',
        )
        + '</p>',
        unsafe_allow_html=True,
    )


def dm(d):
    """Short day/month for display in the current language."""
    return pd.Timestamp(d).strftime(T.tr('%d/%m', '%d %b'))


def dmy(d):
    return pd.Timestamp(d).strftime(T.tr('%d/%m/%Y', '%d %b %Y'))


def forecast_inits(meta):
    """Initialisations of the forecast shown: all four models from latest.json (`inits`, written after the ensembles
    are archived) when present, otherwise ECMWF and GFS from the run metadata (older runs)."""
    return meta.get('latest_inits') or meta.get('runs') or {}


SYSTEMS = ('ECMWF', 'GFS', 'ECMWF ENS', 'GEFS')
SOURCE_NAMES = {'open-meteo': 'Open-Meteo', 'ecmwf-opendata': 'ECMWF Open Data', 'noaa-aws': 'NOAA (AWS)'}


def cycle_chips(meta):
    """One header chip per system with the run (cycle) it used: ECMWF, GFS, ECMWF ENS, GEFS. A system not on the issue
    day's 12 UTC run (a fallback) gets the Watch border and a tooltip saying so; an ensemble missing from this run shows
    a dash."""
    inits = {**(meta.get('runs') or {}), **(meta.get('latest_inits') or {})}
    issue, _ = T.init_days(inits)
    cycle = None if issue is None else issue + pd.Timedelta(hours=12)
    sources = meta.get('latest_sources') or {}
    fmt = T.tr('%d/%m %H UTC', '%d %b %H UTC')
    chips = []
    for m in SYSTEMS:
        r = inits.get(m)
        if not r:
            tip = T.tr('Ensemble não arquivado nesta rodada.', 'Ensemble not archived in this run.')
            chips.append(f'<span class="badge" title="{T.esc(tip)}">{T.esc(m)} <b>—</b></span>')
            continue
        t = pd.Timestamp(r)
        t = t.tz_convert(None) if t.tzinfo else t
        src = SOURCE_NAMES.get(sources.get(m), sources.get(m))
        tip = T.tr(f'Rodada {t:%d/%m/%Y %H} UTC', f'Run {t:%d %b %Y %H} UTC') + (f' · {src}' if src else '')
        style = ''
        if cycle is not None and t != cycle:
            tip += '. ' + T.tr(
                f'Não é a rodada 12 UTC de {dm(issue)} (dia da emissão): ela não estava disponível.',
                f'Not the 12 UTC run of {dm(issue)} (the issue day): that run was not available.',
            )
            style = f' style="border-color:{T.C["watch"]};background:#FFF6E0"'
        chips.append(f'<span class="badge" title="{T.esc(tip)}"{style}>{T.esc(m)} <b>{t.strftime(fmt)}</b></span>')
    return ''.join(chips)


def mixed_notice(meta):
    """Header chip when the models of this forecast were initialised on different days (latest.json `mixed_init`;
    decided from the initialisations themselves, so older runs without the flag are covered too). '' otherwise."""
    inits = forecast_inits(meta)
    issue, off = T.init_days(inits)
    if not off:
        return ''
    fmt = T.tr('%d/%m %H UTC', '%d %b %H UTC')
    used = ', '.join(f'{m} {pd.Timestamp(r).strftime(fmt)}' for m, r in inits.items() if r)
    det = [m for m in off if m in ('ECMWF', 'GFS')]
    ens = [m for m in off if m not in ('ECMWF', 'GFS')]
    tip = T.tr(
        f'Emissão de {dm(issue)}: nem todas as rodadas 12 UTC desse dia estavam publicadas quando a previsão foi gerada '
        f'(usadas: {used}). Os níveis de {", ".join(off)} vêm de outro dia.'
        + (' Uma rodada seguinte refaz a emissão determinística com as rodadas do mesmo dia.' if det else '')
        + (' Rodadas de ensemble passadas não podem ser obtidas de novo.' if ens else ''),
        f'{dm(issue)} issuance: not every 12 UTC run of that day was published when this forecast was made (used: '
        f'{used}). The {", ".join(off)} levels come from another day.'
        + (' A later run redoes the deterministic issuance with runs of the same day.' if det else '')
        + (' Past ensemble runs cannot be fetched again.' if ens else ''),
    )
    label = T.tr('⚠ rodadas de dias diferentes', '⚠ runs from different days')
    which = ' · '.join(f'{T.esc(m)} {dm(inits[m])}' for m in off)
    return (
        f'<span class="badge" title="{T.esc(tip)}" style="border-color:{T.C["watch"]};'
        f'background:#FFF6E0"><b>{label}</b> · {which}</span>'
    )


@st.cache_data(show_spinner=False)
def load(run_key):
    latest = json.loads((FC / 'latest.json').read_text(encoding='utf-8'))
    run = ROOT / latest['run']
    meta = json.loads((run / 'metadata.json').read_text(encoding='utf-8'))
    meta['latest_inits'] = latest.get('inits')  # all four models, once the ensembles are archived
    meta['latest_sources'] = latest.get('sources')
    df = pd.read_csv(run / 'municipal_levels.csv', parse_dates=['date'], dtype={'codarea': str})
    units = gpd.read_file(STUDY / 'units.geojson')
    units['codarea'] = units.codarea.astype(str)
    roads = gpd.read_file(SPATIAL / 'snv202404_corridors_rs.geojson')
    results = json.loads((STUDY / 'results.json').read_text(encoding='utf-8'))
    return meta, df, units, roads, results


def combine(df, view, ens=None, ix='EDI'):
    """Levels of the chosen scenario: forecast days plus the last observed day (usually today: MERGE day D ends
    12 UTC = 09h Brasília of D). Ensembles: highest level reached with P >= VS.ENSEMBLE_P, with that probability
    ('prob') and the member mean and 90th percentile of the rain; P3 and the index value are not defined for them.
    Multi-model consensus: the same, from the four systems (VS.multimodel), with the mean rain of the systems and
    their number ('n_sys')."""
    last_obs = df.loc[df.source == 'observado', 'date'].max()
    f = df[(df.source == 'previsão') | (df.date == last_obs)]
    cols = ['date', 'codarea', 'nome', 'corridors', 'level', 'P3', 'VAL']
    if view in ('ECMWF', 'GFS'):
        return f[f.model == view][cols].assign(score=lambda x: x.VAL)
    if view in VS.PROBABILISTIC:
        obs = f[(f.date == last_obs) & (f.model == 'ECMWF')][cols]
        pw, pa = ('p_watch_api', 'p_warning_api') if ix == 'API' else ('p_watch', 'p_warning')
        if view == VS.MULTI:  # the four systems of this run (decision log 2026-12-06)
            det = f[f.source == 'previsão'].rename(
                columns={'level': 'fc_level', 'level_api': 'fc_level_api', 'rain_mm': 'fc_rain'}
            )
            m = VS.multimodel(det, ens.rename(columns={'rain_mean': 'fc_rain'}), ['date', 'codarea'])
            n = 'n_systems_api' if ix == 'API' else 'n_systems'
            e = m.assign(rain_mean=m.fc_rain, rain_p90=float('nan'), n_sys=m[n])
        else:
            e = ens[ens.model == view].assign(n_sys=float('nan'))
        e['level'] = VS.ensemble_level(e[pw], e[pa]).fillna(-1).astype(int)
        e['prob'] = e[pa].where(e.level == 2, e[pw])  # Normal: probability of Watch or above
        names = df[['codarea', 'nome', 'corridors']].drop_duplicates('codarea')
        e = e[e.date > last_obs].merge(names, on='codarea').assign(P3=float('nan'), VAL=float('nan'))
        out = pd.concat([obs, e[cols + ['prob', 'rain_mean', 'rain_p90', 'n_sys']]], ignore_index=True)
        return out.assign(score=out.prob)
    piv = f.pivot_table(index=['date', 'codarea', 'nome', 'corridors'], columns='model', values='level').reset_index()
    agg = piv[['ECMWF', 'GFS']].min(axis=1) if view == 'consensus' else piv[['ECMWF', 'GFS']].max(axis=1)
    piv['level'] = agg.fillna(-1).astype(int)
    # values shown next to the level follow the same scenario (min for consensus, max for worst case)
    extra = f.groupby(['date', 'codarea'])[['P3', 'VAL']].agg('min' if view == 'consensus' else 'max').reset_index()
    return piv.merge(extra, on=['date', 'codarea']).assign(score=lambda x: x.VAL)


def prob_text(level, p):
    """'Watch 70%' (level reached and its probability); Normal: 'P(Watch) 20%'. In the current language."""
    if p is None or p != p:
        return ''
    if level >= 1:
        return f'{T.level_name(int(level))} {T.num(p * 100, 0)}%'
    return T.tr('P(atenção) ', 'P(Watch) ') + f'{T.num(p * 100, 0)}%'


def ens_rain_text(r):
    """'mean rain 12 mm (p90 30 mm)' for an ensemble municipality-day; multi-model consensus: 'mean rain 12 mm
    (4 of 4 systems)'. In the current language."""
    n = getattr(r, 'n_sys', float('nan'))
    if n == n:
        return (
            T.tr('chuva média ', 'mean rain ')
            + f'{T.num(r.rain_mean, 0)} mm '
            + T.tr(f'({int(n)} de 4 sistemas)', f'({int(n)} of 4 systems)')
        )
    return T.tr('chuva média ', 'mean rain ') + f'{T.num(r.rain_mean, 0)} mm (p90 {T.num(r.rain_p90, 0)} mm)'


def corridor_table(levels):
    rows = []
    for br in CORRIDORS:
        sub = levels[levels.corridors.str.split('/').apply(lambda x: br in x)]
        for day, g in sub.groupby('date'):
            # Display rule (not validated): highest level present in >= 20% of the corridor municipalities.
            valid = g[g.level >= 0]
            share_att, share_alert = (valid.level >= 1).mean(), (valid.level == 2).mean()
            level = (
                -1
                if valid.empty
                else (2 if share_alert >= CORRIDOR_SHARE else (1 if share_att >= CORRIDOR_SHARE else 0))
            )
            rows.append(
                {
                    'BR': 'BR-' + br,
                    'date': day,
                    'level': level,
                    'n_att': int((g.level >= 1).sum()),
                    'n_alert': int((g.level == 2).sum()),
                    'n': len(g),
                    # ensembles: highest probability of the corridor's level among its municipalities
                    'pmax': float(g.loc[g.level == level, 'prob'].max())
                    if 'prob' in g and level >= 1
                    else float('nan'),
                }
            )
    return pd.DataFrame(rows)


def deck(units, roads, levels_day, nodes, ix='EDI', refs=None):
    extra = [c for c in ('prob', 'rain_mean', 'rain_p90', 'n_sys') if c in levels_day]
    u = units.merge(levels_day[['codarea', 'level', 'P3', 'VAL'] + extra], on='codarea', how='left')
    u['level'] = u.level.fillna(-1).astype(int)
    u['fill'] = u.level.map(lambda l: T.LEVEL_RGB[l] + [165] if l >= 0 else [184, 194, 206, 90])
    u['level_name'] = u.level.map(lambda l: T.level_names()[l] if l >= 0 else T.nodata_name().lower())

    def info(r):
        if hasattr(r, 'prob') and r.prob == r.prob:  # ensemble: level probability and member rain
            return f'{prob_text(r.level, r.prob)} · {ens_rain_text(r)}'
        p3 = f'{T.num(r.P3, 0)} mm' if pd.notna(r.P3) else '–'
        return f'P3: {p3} · {ix}: {fmt_index(r.VAL, ix, refs)}'

    u['info'] = [info(r) for r in u.itertuples()] if len(u) else []
    geo = json.loads(u[['nome', 'corridors', 'level_name', 'info', 'fill', 'geometry']].to_json())
    paths = [
        {
            'path': [
                list(c) for c in (g.coords if g.geom_type == 'LineString' else [p for l in g.geoms for p in l.coords])
            ],
            'br': 'BR-' + br,
        }
        for g, br in zip(roads.geometry, roads.Codigo_BR)
    ]
    layers = [
        pdk.Layer(
            'GeoJsonLayer',
            geo,
            pickable=True,
            stroked=True,
            filled=True,
            get_fill_color='properties.fill',
            get_line_color=[255, 255, 255, 230],
            line_width_min_pixels=0.7,
        ),
        pdk.Layer(
            'PathLayer', paths, get_path='path', get_color=[31, 58, 95, 235], width_min_pixels=2.4, pickable=False
        ),
        pdk.Layer(
            'ScatterplotLayer',
            nodes,
            get_position='[lon, lat]',
            get_radius=4200,
            radius_min_pixels=5,
            get_fill_color=[15, 27, 45, 235],
            get_line_color=[255, 255, 255],
            stroked=True,
            line_width_min_pixels=1.2,
            pickable=True,
        ),
    ]
    tooltip = {
        'html': '<b>{nome}</b> {municipality}<br/>{level_name} {kind}<br/>{info}<br/>{corridors} {route}',
        'style': {'backgroundColor': T.C['panel'], 'color': T.C['text'], 'fontSize': '12px'},
    }
    view = pdk.ViewState(latitude=-30.0, longitude=-52.6, zoom=5.9, pitch=0)
    return pdk.Deck(
        layers=layers,
        initial_view_state=view,
        tooltip=tooltip,
        map_style='https://basemaps.cartocdn.com/gl/positron-gl-style/style.json',
    )


def timeline(ctab_by_model):
    data = pd.concat([t.assign(model=m) for m, t in ctab_by_model.items()])
    data['level_name'] = data.level.map(T.level_name)
    data['dia'] = data.date.map(dm)
    data['linha'] = data.BR + ' · ' + data.model.map(model_name)
    data['prob'] = [
        f'{T.level_name(int(lv))} {T.num(p * 100, 0)}%' if p == p and lv >= 1 else '–'
        for lv, p in zip(data.level, data.pmax if 'pmax' in data else [float('nan')] * len(data))
    ]
    day_order = list(dict.fromkeys(data.sort_values('date').dia))
    chart = (
        alt.Chart(data)
        .mark_rect(cornerRadius=3, stroke=T.C['bg'], strokeWidth=2)
        .encode(
            x=alt.X('dia:O', title=None, sort=day_order, axis=alt.Axis(labelColor=T.C['muted'], labelAngle=0)),
            y=alt.Y('linha:N', title=None, axis=alt.Axis(labelColor=T.C['text'], labelLimit=160)),
            color=alt.Color(
                'level_name:N',
                scale=alt.Scale(domain=T.level_names() + [T.nodata_name()], range=T.LEVEL_COLOR + [T.C['nodata']]),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip('linha:N', title=T.tr('Corredor · modelo', 'Corridor · model')),
                alt.Tooltip('dia:O', title=T.tr('Dia (12 UTC)', 'Day (12 UTC)')),
                alt.Tooltip('level_name:N', title=T.tr('Nível', 'Level')),
                alt.Tooltip('n_att:Q', title=T.tr('Municípios ≥ atenção', 'Municipalities ≥ Watch')),
                alt.Tooltip('n_alert:Q', title=T.tr('Municípios em alerta', 'Municipalities at Warning')),
                alt.Tooltip('prob:N', title=T.tr('Ensemble: maior probabilidade', 'Ensemble: highest probability')),
            ],
        )
    )
    text = chart.mark_text(fontSize=11, fontWeight='bold').encode(
        text=alt.Text('n_att:Q'),
        color=alt.condition(alt.datum.level_name == T.level_names()[1], alt.value('#0F1B2D'), alt.value('#FFFFFF')),
    )
    return (
        (chart + text)
        .properties(height=34 * data.linha.nunique())
        .configure_view(stroke=None)
        .configure(background=T.C['panel'])
        .configure_axis(labelColor=T.C['text'], domain=False, ticks=False)
    )


def briefing_accuracy(daily, ix, acc30):
    """Top block of the PDF briefing: the 30-day overall hit rate of every model (wording of the cards) and the
    best-model sentence with its detected and false shares."""
    if daily is None or not acc30:
        return None
    acc_word = ' · ' + T.tr('acumulando', 'accumulating')  # the PDF font has no hourglass glyph
    line = f'{T.tr(*CSI_NAME)} ({ix}):  ' + '  ·  '.join(
        csi_label(m, acc30).replace(' ⏳', acc_word) for m in acc30['models']
    )
    common = VS.accuracy(daily, ix, 'common')
    ndays = max((x['pooled']['days'] for x in common['models'].values()), default=0)
    span = f'{dm(common["common_start"])}–{dm(common["end"])}, {ndays} ' + T.tr('dias', 'days')
    ready = common['models'] and all(x['pooled']['status'] != 'accumulating' for x in common['models'].values())
    b = VS.best_model(common if ready else acc30)
    x = (common if ready else acc30)['models'][b]['pooled'] if b else None
    # at most two lines under the scores (the page has no room for a third): the best model, with detected and false
    # worded so that they define themselves, where it was compared, and the formula of the overall hit rate
    pod_far = (
        T.tr(
            f'detectou {pct(x["POD"])} dos eventos, falsos {pct(x["FAR"])} dos alertas',
            f'detected {pct(x["POD"])} of events, false {pct(x["FAR"])} of alerts',
        )
        if b
        else ''
    )
    if b and ready:
        best = T.tr(
            f'Maior acerto geral: {model_name(b)}, {pct(x["CSI"])} ({pod_far}; {x["events"]} eventos), no período comum aos seis '
            f'modelos ({span}). ',
            f'Best overall hit rate: {model_name(b)}, {pct(x["CSI"])} ({pod_far}; {x["events"]} events), over the period common to all '
            f'six models ({span}). ',
        )
    else:
        best = T.tr(
            f'Período comum aos modelos ({span}) ainda curto; acima, modelos com ≥ {VS.MIN_DAYS} dias em 30. ',
            f'Period common to all models ({span}) still short; above, models with ≥ {VS.MIN_DAYS} days in the last 30. ',
        ) + (
            T.tr(
                f'Maior acerto geral: {model_name(b)}, {pct(x["CSI"])} ({pod_far}). ',
                f'Best overall hit rate: {model_name(b)}, {pct(x["CSI"])} ({pod_far}). ',
            )
            if b
            else ''
        )
    note = best + T.tr(f'{CSI_NAME[0]} = {CSI_HELP[0]}.', f'{CSI_NAME[1]} = {CSI_HELP[1]}.')
    return {
        'title': T.tr(
            f'Como os modelos estão acertando agora · {WINDOW_30D[0].lower()} · índice {ix}',
            f'How the models are verifying now · {WINDOW_30D[1].lower()} · {ix} index',
        ),
        'line': line,
        'note': note,
    }


def briefing_file_name(ix):
    """PDF file name with the index, so the EDI and API versions can be kept side by side."""
    return T.tr(
        f'briefing-potencial-inundacao-corredores-rs-{ix.lower()}.pdf',
        f'rs-corridor-flood-potential-briefing-{ix.lower()}.pdf',
    )


def render():
    T.apply()
    if not (FC / 'latest.json').exists():
        st.warning(
            T.tr(
                'Previsão por corredor ainda não gerada. Rode `python -m floodwatch.forecast`.',
                'Corridor forecast not generated yet. Run `python -m floodwatch.forecast`.',
            )
        )
        return
    meta, df, units, roads, results = load(str((FC / 'latest.json').stat().st_mtime))
    # index: EDI or API; runs made before the API was added only have the EDI
    rules = run_rules(meta)
    has_api = 'level_api' in df and 'API' in rules
    if '_ix' not in st.session_state:  # EDI is the default; ?ix=API opens the API
        st.session_state['_ix'] = asked_index(has_api, st.query_params.get('ix', ''))
    ix = st.session_state['_ix'] if has_api else DEFAULT_INDEX
    if ix == 'API':
        df = df.assign(level=df.level_api, VAL=df.API)
    else:
        df = df.assign(VAL=df.EDI)
    thr = rules[ix]
    fv = lambda v: fmt_index(v, ix, {'attention': thr['attention'], 'alert': thr['alert']})
    created = pd.Timestamp(meta['created_utc'])
    age_h = (pd.Timestamp.now(tz='UTC') - created).total_seconds() / 3600
    if age_h > 36:
        st.warning(
            T.tr(
                f'Previsão gerada há {age_h:.0f} h ({created:%d/%m %H:%M} UTC). Atualize com: python -m floodwatch.forecast',
                f'Forecast generated {age_h:.0f} h ago ({created:%d %b %H:%M} UTC). Update with: python -m floodwatch.forecast',
            )
        )
    states = meta.get('antecedent_product_last_30d', {})
    weak = {k: n for k, n in states.items() if k not in ('final', 'late')}
    missing = 30 - sum(states.values())
    # The newest 1-2 days are normally still 'early' (CPTEC replaces them with 'late' later): that is not worth a warning.
    if sum(weak.values()) > 2 or set(weak) - {'early'} or missing > 0:
        days_word = lambda n: T.tr('dia' if n == 1 else 'dias', 'day' if n == 1 else 'days')
        parts = [f'{n} {days_word(n)} {k}' for k, n in weak.items()] + (
            [f'{missing} {days_word(missing)} {T.tr("sem dado", "missing")}'] if missing > 0 else []
        )
        st.info(
            T.tr(
                'Chuva observada dos últimos 30 dias incompleta ou muito preliminar (',
                'Observed rainfall of the last 30 days is incomplete or very preliminary (',
            )
            + ', '.join(parts)
            + T.tr(
                '). Os níveis podem mudar quando o CPTEC publicar a versão consolidada.',
                '). Levels may change when CPTEC publishes the consolidated version.',
            )
        )
    oos, with_trigger, rule25 = rule_skill(results, ix)
    river, n_river = river_skill(ix, with_trigger)
    v25 = (
        json.loads((STUDY / 'validation_2025.json').read_text(encoding='utf-8')).get(f'{ix}_attention')
        if (STUDY / 'validation_2025.json').exists()
        else None
    )  # pre-registered 2025 test (index threshold only)

    st.markdown(
        f'<div class="topbar"><div><div class="title">{T.tr("Monitor de Potencial de Inundação · Corredores Rodoviários RS", "Flood Potential Monitor · RS Highway Corridors")}</div>'
        f'<div class="sub">BR-116 · BR-386 · BR-290 · {len(units)} {T.tr("municípios · próximos dias", "municipalities · coming days")}</div></div>'
        f'<div class="badges">{cycle_chips(meta)}'
        f'{mixed_notice(meta)}'
        f'<span class="badge" title="{T.tr("Último arquivo diário MERGE/CPTEC publicado (12 UTC a 12 UTC). Depois disso, a página usa a previsão.", "Last published MERGE/CPTEC daily file (12 UTC to 12 UTC). After that, the page uses the forecast.")}">'
        f'{T.tr("Chuva observada até", "Observed rainfall up to")} <b>{dm(meta["observed_cutoff"])} 12 UTC</b></span>'
        f'<span class="badge">{T.tr("Atenção", "Watch")} <b>{rule_text(thr, fv, ix)}</b> · {T.tr("Alerta", "Warning")} <b>{ix} ≥ {fv(thr["alert"])}</b></span></div></div>',
        unsafe_allow_html=True,
    )

    # one filter bar (index · model · day), then the six accuracy cards, then the map
    daily = load_daily(daily_key())
    acc30 = accuracy_cached(daily_key(), ix, '30d') if daily is not None else None
    ens = load_ensemble(str((FC / 'latest.json').stat().st_mtime))
    VIEW = view_options(ens is not None)
    c0, c1, c2 = st.columns([1.2, 3.05, 1.7])
    cards = st.container()
    if '_view' not in st.session_state or st.session_state['_view'] not in VIEW:
        asked_view = str(st.query_params.get('cen', ''))
        st.session_state['_view'] = asked_view if asked_view in VIEW else DEFAULT_VIEW
    if has_api:
        c0.radio(
            T.tr('Índice de potencial de inundação', 'Flood-potential index'),
            INDICES,
            key='_ix',
            format_func=index_labels().get,
            horizontal=True,
            help=T.tr(*INDEX_HELP),
        )
    hit = model_hit_rate()
    hist = (
        T.tr(
            ' Acerto histórico em dias de chuva forte (≥ 20 mm), D+1 a D+3, rodadas de 2024–2026: ',
            ' Historical hit rate on heavy-rain days (≥ 20 mm), D+1 to D+3, 2024–2026 runs: ',
        )
        + ', '.join(f'{m} {T.num(v * 100, 0)}%' for m, v in hit.items())
        + '.'
        if hit
        else ''
    )
    view = c1.radio(
        T.tr('Modelo de previsão', 'Forecast model'),
        list(VIEW),
        key='_view',
        format_func=VIEW.get,
        horizontal=True,
        help=T.tr(
            'ECMWF IFS (centro europeu) e NOAA GFS (EUA): modelos globais determinísticos, rodada das 12 UTC, via Open-Meteo, '
            'grade de 0,25°. Consenso = menor nível entre os dois (só alerta se ambos indicarem). Consenso multimodelo = os '
            'quatro sistemas com o mesmo peso (nível com P ≥ 0,5; até D+7). ECMWF ENS (50 membros, ECMWF Open Data) e '
            f'GEFS (31, NOAA): ensembles na grade de 0,5°; nível = o mais alto atingido com probabilidade ≥ {T.num(VS.ENSEMBLE_P, 1)}. '
            'A chuva é somada na janela de 12 a 12 UTC e agregada na bacia a montante de cada município. '
            'O acerto de cada modelo (últimos 30 dias, previsões para 1 a 3 dias à frente, no índice selecionado) está nos cartões abaixo.'
            + hist,
            'ECMWF IFS (European centre) and NOAA GFS (USA): deterministic global models, 12 UTC run, via Open-Meteo, '
            '0.25° grid. Consensus = the lower level of the two (warns only if both agree). Multi-model consensus = the four '
            'systems with equal weight (level with P ≥ 0.5; to D+7). ECMWF ENS (50 members, ECMWF Open Data) and '
            f'GEFS (31, NOAA): ensembles on the 0.5° grid; level = the highest level reached with probability ≥ {T.num(VS.ENSEMBLE_P, 1)}. '
            'Rainfall is summed over the 12-12 UTC window and aggregated over each municipality’s upstream basin. '
            'Each model’s accuracy (last 30 days, forecasts 1 to 3 days ahead, for the selected index) is on the cards below.'
            + hist,
        ),
    )
    st.html(''.join(option_mark_css(k + 1, MODEL_HELP[VIEWS[v]]) for k, v in enumerate(VIEW) if VIEWS[v] in MODEL_HELP))
    view_label = model_name(VIEWS[view])
    is_ens = view in VS.PROBABILISTIC  # level with its probability (ensembles and the multi-model consensus)
    with cards:
        accuracy_cards(daily, ix, acc30, view, off_cycle=load_off_cycle(verification_key()))
    levels = combine(df, view, ens, ix)
    if is_ens:
        det_end = df.loc[df.source == 'previsão', 'date'].max()
        ens_end = levels.date.max()
        lead_end = int((ens_end - df.loc[df.source == 'observado', 'date'].max()).days)
        if ens_end < det_end:
            c1.caption(
                T.tr(
                    f'Horizonte do {view_label}: até {dm(ens_end)} (D+{lead_end}); '
                    f'os modelos determinísticos vão até {dm(det_end)}.',
                    f'{view_label} horizon: to {dm(ens_end)} (D+{lead_end}); '
                    f'the deterministic models reach {dm(det_end)}.',
                )
            )
    days = sorted(levels.date.unique())
    ctab = corridor_table(levels)

    peak = ctab.groupby('BR')['level'].max()
    worst_day = ctab.sort_values(['level', 'n_att'], ascending=False).iloc[0] if len(ctab) else None
    mun_peak = levels.groupby('codarea')['level'].max()
    share = f'{T.num(CORRIDOR_SHARE * 100, 0)}%'

    def corridor_detail(min_level):
        pairs = []
        for br in CORRIDORS:
            t = ctab[ctab.BR == 'BR-' + br]
            hit = t[t.level >= min_level]
            if len(hit):
                d0, d1 = dm(hit.date.min()), dm(hit.date.max())
                span = d0 if d0 == d1 else f'{d0}–{d1}'
                n = len(hit)
                txt = f'{T.chip(int(hit.level.max()))} {span} · {n} {T.tr("dia" if n == 1 else "dias", "day" if n == 1 else "days")}'
            else:
                txt = T.tr('não atinge', 'not reached')
            pairs.append((f'BR-{br}', txt))
        if T.lang() == 'en':
            rule = 'Warning' if min_level == 2 else 'Watch or Warning'
            return (
                T.detail_rows(pairs)
                + f'<p class="note" style="margin-top:6px">A corridor enters {rule} on a day when at least '
                f'{share} of its municipalities are at that level (display rule, not validated). Scenario: {T.esc(view_label)} · '
                f'{ix} index.</p>'
            )
        rule = 'alerta' if min_level == 2 else 'atenção ou alerta'
        return (
            T.detail_rows(pairs)
            + f'<p class="note" style="margin-top:6px">Um corredor entra em {rule} no dia em que pelo menos '
            f'{share} dos seus municípios estão nesse nível (regra de exibição, não validada). Cenário: {T.esc(view_label)} · '
            f'índice {ix}.</p>'
        )

    first = (
        levels[levels.level >= 1]
        .sort_values('date')
        .groupby('nome')
        .agg(dia=('date', 'first'), pico=('level', 'max'))
        .sort_values(['dia', 'pico'], ascending=[True, False])
    )
    mun_detail = (
        T.tr(
            f'<p class="note">Nenhum município em atenção no horizonte ({index_tag(ix)}).</p>',
            f'<p class="note">No municipality at Watch within the horizon ({index_tag(ix)}).</p>',
        )
        if first.empty
        else T.tr(
            f'<p class="note">Data = primeiro dia em atenção no horizonte ({index_tag(ix)}).</p>',
            f'<p class="note">Date = first day at Watch within the horizon ({index_tag(ix)}).</p>',
        )
        + T.detail_rows([(n, f'{T.chip(int(x.pico))} {dm(x.dia)}') for n, x in first.head(25).iterrows()])
        + (
            T.tr(
                f'<p class="note">… e mais {len(first) - 25}.</p>', f'<p class="note">… and {len(first) - 25} more.</p>'
            )
            if len(first) > 25
            else ''
        )
    )
    if worst_day is not None and worst_day.level > 0:
        wd = levels[levels.date == worst_day.date]
        on_br = wd[wd.corridors.str.split('/').apply(lambda x: worst_day.BR[3:] in x)]
        top = on_br.sort_values('VAL', ascending=False).iloc[0] if on_br.VAL.notna().any() else None
        crit_detail = T.detail_rows(
            [
                (T.tr('Corredor', 'Corridor'), f'{worst_day.BR} · {T.level_name(int(worst_day.level))}'),
                (T.tr('Municípios ≥ atenção', 'Municipalities ≥ Watch'), f'{worst_day.n_att}/{worst_day.n}'),
                (T.tr('Municípios em alerta', 'Municipalities at Warning'), f'{worst_day.n_alert}'),
                (
                    T.tr(f'Maior {ix}', f'Highest {ix}'),
                    f'{fv(top.VAL)} · {T.esc(top.nome)}' if top is not None else '–',
                ),
                (
                    T.tr('Rede inteira', 'Whole network'),
                    f'{int((wd.level >= 1).sum())} {T.tr("de", "of")} {wd.codarea.nunique()}',
                ),
            ]
        ) + T.tr(
            f'<p class="note" style="margin-top:6px">Atenção: {rule_text(thr, fv, ix)}. Alerta: {ix} ≥ {fv(thr["alert"])}. '
            f'Dia com o maior nível de corredor; empate desfeito pelo número de municípios em atenção.</p>',
            f'<p class="note" style="margin-top:6px">Watch: {rule_text(thr, fv, ix)}. Warning: {ix} ≥ {fv(thr["alert"])}. '
            f'Day with the highest corridor level; ties broken by the number of municipalities at Watch.</p>',
        )
    else:
        crit_detail = T.tr(
            f'<p class="note">Nenhum dia com corredor em atenção neste cenário ({index_tag(ix)}).</p>',
            f'<p class="note">No day with a corridor at Watch in this scenario ({index_tag(ix)}).</p>',
        )
    skill_rows = [
        (
            T.tr('Detectados 2013–24 (S2iD)', 'Detected 2013–24 (S2iD)'),
            f'{T.num(oos["POD"] * 100, 0)}% ({T.num(oos["POD_CI95"][0] * 100, 0)}–{T.num(oos["POD_CI95"][1] * 100, 0)}%)',
        ),
        (T.tr('Atenção sem evento', 'Watch, no event'), f'{T.num(oos["POFD"] * 100, 1)}%'),
        ('TSS 2013–24', f'{T.num(oos["TSS"], 2)} ({T.num(oos["TSS_CI95"][0], 2)}–{T.num(oos["TSS_CI95"][1], 2)})'),
    ]
    if v25:
        skill_rows.append(
            (
                T.tr('Teste 2025 · só o limiar do índice', '2025 test · index threshold only'),
                f'{T.num(v25["POD"] * 100, 0)}% · TSS {T.num(v25["TSS"], 2)}',
            )
        )
    if rule25:
        skill_rows.append(
            (
                T.tr('2025 · regra com gatilho (descritivo)', '2025 · rule with trigger (descriptive)'),
                f'{T.num(rule25["POD"] * 100, 0)}% · TSS {T.num(rule25["TSS"], 2)}',
            )
        )
    record = T.tr(  # formerly the sentence under the cards; kept here so nothing is lost
        f'Histórico com chuva <b>observada</b> (regra {ix}): registros S2iD 2013–2024, fora da amostra, detecção '
        f'{T.num(oos["POD"] * 100, 0)}% e TSS {T.num(oos["TSS"], 2)}'
        + (
            f'; teste independente de 2025, detecção {T.num(v25["POD"] * 100, 0)}% e TSS {T.num(v25["TSS"], 2)}'
            if v25
            else ''
        )
        + '. Detalhes na página Estudo do limiar.',
        f'Record with <b>observed</b> rainfall ({ix} rule): S2iD records 2013–2024, out of sample, detection '
        f'{T.num(oos["POD"] * 100, 0)}% and TSS {T.num(oos["TSS"], 2)}'
        + (
            f'; independent 2025 test, detection {T.num(v25["POD"] * 100, 0)}% and TSS {T.num(v25["TSS"], 2)}'
            if v25
            else ''
        )
        + '. Details on the Threshold study page.',
    )
    skill_detail = (
        f'<p style="margin-bottom:8px">{record}</p>'
        + T.detail_rows(skill_rows)
        + T.s2id_vs_rivers(oos, river, n_river)
        + T.tr(
            '<p class="note" style="margin-top:6px">Entre parênteses, IC95%. Medido com chuva <b>observada</b> (MERGE), deixando um ano '
            'de fora por vez. Com chuva <b>prevista</b>, o acerto dos níveis é menor (hindcast 2024–2025, protocolo §9.5); veja no topo da página como cada modelo está acertando agora.</p>',
            '<p class="note" style="margin-top:6px">In brackets, 95% CI. Measured with <b>observed</b> rainfall (MERGE), leaving one year '
            'out at a time. With <b>forecast</b> rainfall, the skill of the levels is lower (2024–2025 hindcast, protocol §9.5); the top of the page shows how each model is verifying now.</p>',
        )
    )
    has_crit = worst_day is not None and worst_day.level > 0

    def status_cards():
        T.kpis(
            [
                (
                    T.tr('Corredores em alerta', 'Corridors at Warning'),
                    f'{int((peak == 2).sum())}/3',
                    T.tr('algum dia do horizonte', 'on any day in the horizon'),
                    corridor_detail(2),
                ),
                (
                    T.tr('Corredores em atenção', 'Corridors at Watch'),
                    f'{int((peak >= 1).sum())}/3',
                    T.tr('atenção ou alerta', 'Watch or Warning'),
                    corridor_detail(1),
                ),
                (
                    T.tr('Municípios afetados', 'Affected municipalities'),
                    f'{int((mun_peak >= 1).sum())}',
                    T.tr(f'de {len(mun_peak)} no horizonte', f'of {len(mun_peak)} within the horizon'),
                    mun_detail,
                ),
                (
                    T.tr('Dia crítico', 'Critical day'),
                    dm(worst_day.date) if has_crit else '—',
                    worst_day.BR if has_crit else T.tr('sem atenção prevista', 'no Watch forecast'),
                    crit_detail,
                ),
                (
                    T.tr(
                        f'Acerto histórico · {ix} (chuva observada)', f'Historical hit rate · {ix} (observed rainfall)'
                    ),
                    f'{T.num(oos["POD"] * 100, 0)}%',
                    T.tr('S2iD 2013–2024, fora da amostra', 'S2iD 2013–2024, out-of-sample')
                    + (
                        T.tr(
                            f' · cheia dos rios (ANA): {T.num(river["POD"] * 100, 0)}%',
                            f' · river floods (ANA): {T.num(river["POD"] * 100, 0)}%',
                        )
                        if river
                        else ''
                    )
                    + (
                        T.tr(
                            f' · teste 2025: {T.num(v25["POD"] * 100, 0)}%',
                            f' · 2025 test: {T.num(v25["POD"] * 100, 0)}%',
                        )
                        if v25
                        else ''
                    )
                    if (v25 or river)
                    else T.tr(
                        f'eventos detectados fora da amostra · atenção em {T.num(oos["POFD"] * 100, 1)}% dos dias sem evento',
                        f'events detected out-of-sample · Watch on {T.num(oos["POFD"] * 100, 1)}% of non-event days',
                    ),
                    skill_detail,
                ),
            ],
            compact=True,
        )

    # Day D = 24 h rainfall ending 09h Brasília (12 UTC) of D. The window in progress now is the one ending at the next 09h.
    now_br = pd.Timestamp.now(tz='America/Sao_Paulo').tz_localize(None)
    current = now_br.normalize() + pd.Timedelta(days=1 if now_br.hour >= 9 else 0)
    cutoff = pd.Timestamp(meta['observed_cutoff'])
    default_day = next((d for d in days if pd.Timestamp(d) == current), days[0])
    asked = str(st.query_params.get('dia', ''))
    default_day = next((d for d in days if pd.Timestamp(d).strftime('%Y-%m-%d') == asked), default_day)
    opened = str(st.query_params.get('abrir', ''))

    def window_label(d):
        d = pd.Timestamp(d)
        tag = (
            T.tr(' · observado', ' · observed')
            if d <= cutoff
            else T.tr(' · previsão (em curso)', ' · forecast (in progress)')
            if d == current
            else T.tr(' · previsão', ' · forecast')
        )
        return T.tr('até ', 'to ') + T.day_label(d) + ' 09h' + tag

    day = c2.select_slider(
        T.tr('Dia', 'Day'), options=days, value=default_day, format_func=window_label, label_visibility='collapsed'
    )
    c2.caption(
        T.tr(
            f'Dia = chuva de 24 h até as 09h de Brasília (12 UTC, convenção MERGE). Observada até {dm(cutoff)}; depois, previsão.',
            f'Day = 24 h rainfall to 09:00 Brasília time (12 UTC, MERGE convention). Observed to {dm(cutoff)}; then forecast.',
        )
    )

    # current status right below the model accuracy cards and above the map (compact: the map top stays on screen)
    st.markdown(
        f'<div class="note" style="font-size:.78rem;margin:2px 0 4px 2px">'
        f'{T.tr("Situação atual e histórico", "Current status and historical record")} · {index_tag(ix)}</div>',
        unsafe_allow_html=True,
    )
    status_cards()

    en = T.lang() == 'en'
    left, right = st.columns([2.1, 1])
    with left:
        nodes = []
        names = units.set_index('nome')
        for n in NODES:
            if n['municipality'] in names.index:
                g = names.loc[n['municipality']].geometry.representative_point()
                nodes.append({**n, 'kind': n['kind_en'] if en else n['kind_pt'], 'lon': g.x, 'lat': g.y})
        st.pydeck_chart(
            deck(
                units,
                roads,
                levels[levels.date == day],
                nodes,
                ix,
                {'attention': thr['attention'], 'alert': thr['alert']},
            ),
            height=520,
        )
        T.legend()
    with right:
        st.markdown(
            '<div class="section">'
            + T.tr('Situação por corredor', 'Status by corridor')
            + f' · {index_tag(ix)} · {dm(day)}</div>',
            unsafe_allow_html=True,
        )
        for br in CORRIDORS:
            t = ctab[(ctab.BR == 'BR-' + br)]
            today = t[t.date == day]
            lvl = int(today.level.iloc[0]) if len(today) else 0
            pk = t.sort_values(['level', 'n_att'], ascending=False).iloc[0] if len(t) else None
            hubs = [
                n['municipality']
                for n in nodes
                if br in n['route']
                and levels[(levels.date == day) & (levels.nome == n['municipality'])].level.max() >= 1
            ]
            on_br = levels[levels.corridors.str.split('/').apply(lambda x: br in x)]
            # day strip: each day is a link that selects that day for the whole page (map, cards and lists)
            active = on_br[(on_br.date == day) & (on_br.level >= 1)].sort_values(['level', 'score'], ascending=False)
            lst = (
                T.detail_rows(
                    [
                        (
                            a.nome,
                            f'{T.chip(int(a.level))} {prob_text(a.level, a.prob)} · {ens_rain_text(a)}'
                            if is_ens and a.prob == a.prob
                            else f'{T.chip(int(a.level))} {ix} {fv(a.VAL)} · P3 {T.num(a.P3, 0)} mm',
                        )
                        for a in active.itertuples()
                    ]
                )
                if len(active)
                else T.tr(
                    '<p class="note">Nenhum município em atenção neste dia.</p>',
                    '<p class="note">No municipality at Watch on this day.</p>',
                )
            )
            labels = ''
            for x in t.sort_values('date').itertuples():
                fg = T.LEVEL_TEXT[int(x.level)] if x.level >= 0 else T.C['text']
                href = f'?dia={pd.Timestamp(x.date):%Y-%m-%d}&lang={T.lang()}&abrir={br}&cen={quote(view)}&ix={ix}'
                labels += (
                    f'<a class="daychip{" sel" if x.date == day else ""}" href="{href}" target="_self" '
                    f'title="{T.day_label(x.date)}: {T.level_name(int(x.level))} · {x.n_att}/{x.n}" '
                    f'style="background:{T.level_color(int(x.level))};color:{fg}">{pd.Timestamp(x.date):%d}</a>'
                )
            day_block = (
                f'<div class="daystrip">{labels}</div>'
                f'<p class="note" style="margin:0 0 6px 0">{T.tr("Clique em um dia para selecioná-lo na página.", "Click a day to select it on the page.")}</p>'
                f'<div class="section">{T.tr("Municípios em atenção ou alerta", "Municipalities at Watch or Warning")} · {T.day_label(day)}</div>{lst}'
            )
            st.markdown(
                f'<details class="card corr more"{" open" if opened == br else ""} style="--lvl:{T.level_color(lvl)}"><summary><div class="row"><h4>BR-{br}</h4>{T.chip(lvl)}</div>'
                f'<div class="row"><span>{T.tr("Municípios ≥ atenção", "Municipalities ≥ Watch")}</span><b>{int(today.n_att.iloc[0]) if len(today) else 0}/{int(today.n.iloc[0]) if len(today) else 0}</b></div>'
                f'<div class="row"><span>{T.tr("Pico no horizonte", "Peak within the horizon")}</span><b>{T.level_name(int(pk.level)) if pk is not None else "—"}'
                f'{" · " + dm(pk.date) if pk is not None and pk.level > 0 else ""}</b></div>'
                f'<div class="row"><span>{T.tr("Polos expostos", "Exposed hubs")}</span><b>{", ".join(hubs) if hubs else T.tr("nenhum", "none")}</b></div>'
                f'<div class="action">{T.esc(T.tr(ACTIONS_PT[lvl], ACTIONS_EN[lvl]))}</div><span class="hint">{T.tr("ver municípios e dias", "view municipalities and days")}</span></summary>'
                f'<div class="d"><div class="section" style="margin-top:0">{T.tr("Nível do corredor por dia", "Corridor level by day")}</div>'
                f'{day_block}'
                + T.tr(
                    f'<p class="note" style="margin-top:6px">Valores do cenário {T.esc(view_label)}. '
                    + (
                        'API = índice de precipitação antecedente (Kohler &amp; Linsley, 1951), k = 0,90'
                        if ix == 'API'
                        else 'EDI = índice baseado na precipitação efetiva'
                    )
                    + f' (atenção: {rule_text(thr, fv, ix)}); P3 = chuva acumulada em 3 dias. Chuva = média da bacia a montante do município (ottobacias ANA).</p></div></details>',
                    f'<p class="note" style="margin-top:6px">Values for the {T.esc(view_label)} scenario. '
                    + (
                        'API = antecedent precipitation index (Kohler &amp; Linsley, 1951), k = 0.90'
                        if ix == 'API'
                        else 'EDI = effective precipitation-based index'
                    )
                    + f' (Watch: {rule_text(thr, fv, ix)}); P3 = 3-day accumulated rainfall. Rainfall = mean over the municipality’s upstream basin (ANA Otto-coded basins).</p></div></details>',
                ),
                unsafe_allow_html=True,
            )

    st.markdown(
        '<div class="section">'
        + T.tr(
            f'Linha do tempo · corredor × dia · índice {ix} · número = municípios em atenção ou alerta',
            f'Timeline · corridor × day · {ix} index · number = municipalities at Watch or Warning',
        )
        + '</div>',
        unsafe_allow_html=True,
    )
    by_model = {m: corridor_table(combine(df, m)) for m in ('ECMWF', 'GFS')}
    if is_ens:
        by_model[view] = ctab
    st.altair_chart(timeline(by_model), width='stretch')

    a, b = st.columns([1.3, 1])
    with a:
        st.markdown(
            '<div class="section">'
            + T.tr('Feed de alertas · municípios · ', 'Alert feed · municipalities · ')
            + f'{index_tag(ix)} · '
            + T.day_label(day)
            + '</div>',
            unsafe_allow_html=True,
        )
        feed = levels[(levels.date == day) & (levels.level >= 1)].sort_values(
            ['level', 'score'], ascending=[False, False]
        )
        if feed.empty:
            st.markdown(
                '<div class="card note">'
                + T.tr(
                    f'Nenhum município em atenção ou alerta em {T.day_label(day)} neste cenário.',
                    f'No municipality at Watch or Warning on {T.day_label(day)} in this scenario.',
                )
                + '</div>',
                unsafe_allow_html=True,
            )
        else:
            # first day of the current continuous Watch-or-above spell, to tell new entries from ongoing ones
            act = levels[levels.level >= 1]

            def since(code):
                ds = sorted(act[(act.codarea == code) & (act.date <= day)].date)
                start = ds[-1] if ds else day
                for d in reversed(ds[:-1]):
                    if (start - d).days == 1:
                        start = d
                    else:
                        break
                return start

            first_day = min(levels.date)

            def feed_info(r):
                if is_ens and r.prob == r.prob:
                    return f'{prob_text(r.level, r.prob)} · {ens_rain_text(r)}'
                return f'P3 {T.num(r.P3, 0)} mm · {ix} {fv(r.VAL)}'

            rows = []
            for r in feed.head(20).itertuples():
                st0 = since(r.codarea)
                n_days = (pd.Timestamp(day) - pd.Timestamp(st0)).days + 1
                prev = levels[
                    (levels.codarea == r.codarea) & (levels.date == pd.Timestamp(day) - pd.Timedelta(days=1))
                ].level
                prev = int(prev.iloc[0]) if len(prev) else None
                if prev is not None and prev < int(r.level) and prev >= 1:
                    tag = T.tr('subiu de nível', 'escalated')
                elif n_days == 1 and day != first_day:
                    tag = T.tr('novo', 'new')
                else:
                    tag = T.tr(f'{n_days}º dia', f'day {n_days}')
                rows.append(
                    f'<div class="feed-item"><span><b>{dm(day)}</b><br><span class="muted" style="font-size:.76rem">{tag}</span></span>'
                    f'<span><b>{T.esc(r.nome)}</b> · BR-{T.esc(r.corridors)}<br><span class="muted">{feed_info(r)}</span></span>'
                    f'{T.chip(int(r.level))}</div>'
                )
            more = (
                T.tr(
                    f'<p class="note">… e mais {len(feed) - 20}.</p>',
                    f'<p class="note">… and {len(feed) - 20} more.</p>',
                )
                if len(feed) > 20
                else ''
            )
            st.markdown(f'<div class="card">{"".join(rows)}{more}</div>', unsafe_allow_html=True)
    with b:
        st.markdown(
            '<div class="section">' + T.tr('Como ler', 'How to read') + f' · {index_tag(ix)}</div>',
            unsafe_allow_html=True,
        )
        att = rule_text(thr, fv, ix)
        alr = f'{ix} ≥ {fv(thr["alert"])}'
        lift_path = STUDY / ('level_lift.json' if ix == 'EDI' else f'level_lift_{ix}.json')
        lift = json.loads((lift_path if lift_path.exists() else STUDY / 'level_lift.json').read_text(encoding='utf-8'))
        lift_att = T.num(lift['atencao']['lift_vs_base'], 1)
        lift_alr = T.num(lift['alerta']['lift_vs_base'], 1)
        npos = results['n']['positives']
        if en:
            how = (
                f'<div class="card"><div class="row"><span>Watch</span><b>{att} · {lift_att}× the average of all days</b></div>'
                f'<div class="row"><span>Warning</span><b>{alr} · {lift_alr}× the average of all days</b></div>'
                f'<p class="note" style="margin-top:8px">Thresholds were calibrated and tested out-of-sample against {npos} official flood '
                f'events (S2iD, 2013–2024) and MERGE observed rainfall. In the forecast they inherit the error of the '
                f'weather model: compare ECMWF and GFS. The level indicates conditions under which an official flood record has '
                f'historically occurred in the municipality, not certainty of a road closure. Details on the <b>Threshold study</b> page.</p>'
                + (
                    '<p class="note"><b>API:</b> <code>antecedent_precipitation_index</code> from <code>climate-indices</code> 3.0.0 with the '
                    'library defaults (k = 0.90), thresholds in mm calibrated with the same procedure as the EDI.</p>'
                    if ix == 'API'
                    else ''
                )
                + '</div>'
            )
        else:
            how = (
                f'<div class="card"><div class="row"><span>Atenção</span><b>{att} · {lift_att}× a média de todos os dias</b></div>'
                f'<div class="row"><span>Alerta</span><b>{alr} · {lift_alr}× a média de todos os dias</b></div>'
                f'<p class="note" style="margin-top:8px">Os limiares foram calibrados e testados fora da amostra com {npos} eventos oficiais '
                f'de inundação (S2iD, 2013–2024) e chuva observada MERGE. Na previsão, eles herdam o erro do modelo '
                f'meteorológico: compare ECMWF e GFS. O nível indica condição em que historicamente houve registro de '
                f'inundação no município, e não a certeza de interdição. Detalhes na página <b>Estudo do limiar</b>.</p>'
                + (
                    '<p class="note"><b>API:</b> <code>antecedent_precipitation_index</code> do <code>climate-indices</code> 3.0.0 com os '
                    'padrões da biblioteca (k = 0,90), limiares em mm calibrados pelo mesmo procedimento do EDI.</p>'
                    if ix == 'API'
                    else ''
                )
                + '</div>'
            )
        st.markdown(how, unsafe_allow_html=True)
        from .briefing import briefing_pdf, daily_rain

        pdf = briefing_pdf(
            {**meta, 'thresholds': {**thr, 'predictor': ix}},
            levels,
            ctab,
            results,
            f'{view_label} · {index_labels()[ix]}',
            units=units,
            roads=roads,
            lang=T.lang(),
            ctab_by_model=by_model,
            rain=daily_rain(df, days),
            accuracy=briefing_accuracy(daily, ix, acc30),
        )
        st.download_button(
            T.tr(
                f'Baixar briefing executivo (PDF) · {index_tag(ix)}',
                f'Download executive briefing (PDF) · {index_tag(ix)}',
            ),
            pdf,
            file_name=briefing_file_name(ix),
            mime='application/pdf',
            width='stretch',
        )
    accuracy_detail(daily, ix, view)
    st.markdown(
        T.tr(
            '<p class="note" style="margin-top:14px">Previsão: ECMWF IFS (ECMWF open data, CC BY 4.0) e NOAA GFS via '
            '<a href="https://open-meteo.com" target="_blank">Open-Meteo.com</a> (CC BY 4.0). Chuva observada: MERGE/CPTEC-INPE. '
            'Municípios: IBGE. Rodovias: DNIT SNV. Mapa: © OpenStreetMap contributors © CARTO. Estudo independente; '
            'para alertas oficiais, siga a Defesa Civil, o CEMADEN e o SGB.</p>',
            '<p class="note" style="margin-top:14px">Forecast: ECMWF IFS (ECMWF open data, CC BY 4.0) and NOAA GFS via '
            '<a href="https://open-meteo.com" target="_blank">Open-Meteo.com</a> (CC BY 4.0). Observed rainfall: MERGE/CPTEC-INPE. '
            'Municipalities: IBGE. Roads: DNIT SNV. Map: © OpenStreetMap contributors © CARTO. Independent study; '
            'for official warnings follow Defesa Civil, CEMADEN and SGB.</p>',
        ),
        unsafe_allow_html=True,
    )
