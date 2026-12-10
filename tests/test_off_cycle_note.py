"""The "other cycle" note on the GEFS, multi-model and ECMWF ENS accuracy cards: the off-cycle issue days read from the
archive (`ensemble.init_utc` vs the issue day's 12 UTC run, floodwatch.verification_summary.off_cycle_issues), the date
until which the note is shown (last such issue day + 30 days), and the note in the rendered cards in PT-BR and English,
shown up to that date and gone after it. Nothing else on the cards changes."""

import pandas as pd
import pytest

from floodwatch import forecast_db, verification_summary as VS


def add_issuance(con, run_id, issue_day, ensembles, ecmwf_hour=12):
    """One archived issuance: ECMWF and GFS of `issue_day` and the ensemble runs used ({model: init})."""
    det = f'{issue_day}T{ecmwf_hour:02d}:00:00+00:00'
    con.execute(
        'INSERT INTO runs (run_id, ecmwf_run, gfs_run, observed_cutoff) VALUES (?, ?, ?, ?)',
        (run_id, det, f'{issue_day}T12:00:00+00:00', issue_day),
    )
    for model, init in ensembles.items():
        for code in ('4300001', '4300002'):
            con.execute(
                'INSERT INTO ensemble (run_id, model, init_utc, date, codarea, lead_days) VALUES (?, ?, ?, ?, ?, 1)',
                (run_id, model, init, issue_day, code),
            )


@pytest.fixture
def archive(tmp_path):
    con = forecast_db.connect(tmp_path / 'forecasts.sqlite')
    add_issuance(
        con, 'r01', '2026-11-30', {'ECMWF ENS': '2026-11-30T12:00:00+00:00', 'GEFS': '2026-12-01T00:00:00+00:00'}
    )
    add_issuance(
        con, 'r02', '2026-12-03', {'ECMWF ENS': '2026-12-03T06:00:00+00:00', 'GEFS': '2026-12-03T12:00:00+00:00'}
    )
    add_issuance(
        con, 'r03', '2026-12-08', {'ECMWF ENS': '2026-12-08T12:00:00+00:00', 'GEFS': '2026-12-08T18:00:00+00:00'}
    )
    # an earlier refresh of 9 Dec (superseded below) and its last refresh, which is what the verification uses
    add_issuance(con, 'r04', '2026-12-09', {'GEFS': '2026-12-09T18:00:00+00:00'})
    add_issuance(
        con, 'r05', '2026-12-09', {'ECMWF ENS': '2026-12-09T12:00:00+00:00', 'GEFS': '2026-12-09T12:00:00+00:00'}
    )
    # pinned from here on (#23): nothing off the 12 UTC run
    add_issuance(
        con, 'r06', '2026-12-10', {'ECMWF ENS': '2026-12-10T12:00:00+00:00', 'GEFS': '2026-12-10T12:00:00+00:00'}
    )
    con.commit()
    yield con
    con.close()


def test_off_cycle_issue_days_come_from_the_archive(archive):
    off = VS.off_cycle_issues(archive)
    assert [e['issue_day'] for e in off['GEFS']] == ['2026-11-30', '2026-12-08']  # 9 Dec: last refresh on 12 UTC
    assert off['GEFS'][0] == {'issue_day': '2026-11-30', 'init': '2026-12-01T00:00:00+00:00', 'later': True}
    assert off['ECMWF ENS'] == [{'issue_day': '2026-12-03', 'init': '2026-12-03T06:00:00+00:00', 'later': False}]


def test_the_issue_day_is_the_newest_deterministic_day(tmp_path):
    con = forecast_db.connect(tmp_path / 'f.sqlite')
    # ECMWF from the day before (a mixed run): the issue day is GFS's, so a GEFS run of that day at 12 UTC is on cycle
    con.execute(
        'INSERT INTO runs (run_id, ecmwf_run, gfs_run, observed_cutoff) VALUES '
        "('r1', '2026-12-08T12:00:00+00:00', '2026-12-09T12:00:00+00:00', '2026-12-09')"
    )
    con.execute(
        'INSERT INTO ensemble (run_id, model, init_utc, date, codarea, lead_days) '
        "VALUES ('r1', 'GEFS', '2026-12-09T12:00:00+00:00', '2026-12-10', '1', 1)"
    )
    assert VS.off_cycle_issues(con) == {}
    con.close()


def test_note_date_is_the_last_off_cycle_issue_day_plus_30_and_it_ends_after_it(archive):
    gefs = VS.off_cycle_issues(archive)['GEFS']
    assert VS.off_cycle_note(gefs, '2026-12-10') == {'until': '2027-01-07', 'later': True}
    assert VS.off_cycle_note(gefs, '2027-01-07') == {'until': '2027-01-07', 'later': True}  # the last day: shown
    assert VS.off_cycle_note(gefs, '2027-01-08') is None  # after it: gone
    assert VS.off_cycle_note([], '2026-12-10') is None and VS.off_cycle_note(None, '2026-12-10') is None


def test_an_earlier_run_in_the_window_makes_the_note_neutral(archive):
    ens = VS.off_cycle_issues(archive)['ECMWF ENS']  # 3 Dec on the 06 UTC run: earlier, not favoured
    assert VS.off_cycle_note(ens, '2026-12-10') == {'until': '2027-01-02', 'later': False}
    mixed = ens + [{'issue_day': '2026-12-07', 'init': '2026-12-07T18:00:00+00:00', 'later': True}]
    assert VS.off_cycle_note(mixed, '2026-12-20')['later'] is False  # both still in the window
    assert VS.off_cycle_note(mixed, '2027-01-03') == {'until': '2027-01-06', 'later': True}  # 3 Dec has left it


def test_multi_model_card_carries_the_gefs_note():
    assert VS.OFF_CYCLE_NOTE == {'ECMWF ENS': 'ECMWF ENS', 'GEFS': 'GEFS', VS.MULTI: 'GEFS'}


def test_verification_json_carries_the_off_cycle_days(archive):
    s = forecast_db.summary(archive)
    assert [e['issue_day'] for e in s['off_cycle']['GEFS']] == ['2026-11-30', '2026-12-08']


# ---------------------------------------------------------------- the cards, PT-BR and English
OFF = {
    'GEFS': [{'issue_day': '2026-12-09', 'init': '2026-12-10T00:00:00+00:00', 'later': True}],
    'ECMWF ENS': [{'issue_day': '2026-12-07', 'init': '2026-12-07T18:00:00+00:00', 'later': True}],
}
NOTE_PT = {  # the PT-BR note, as on the PT-BR page
    'GEFS': 'Até 08/01, parte dos dias usou um ciclo GEFS mais recente que o dos outros modelos, o que favorece o GEFS.',
    'ECMWF ENS': (
        'Até 06/01, parte dos dias usou um ciclo ECMWF ENS mais recente que o dos outros modelos, o que favorece o '
        'ECMWF ENS.'
    ),
}
NOTE_EN = {
    'GEFS': 'Until 08 Jan, some days used a later GEFS cycle than the other models, which favours GEFS.',
    'ECMWF ENS': 'Until 06 Jan, some days used a later ECMWF ENS cycle than the other models, which favours ECMWF ENS.',
}
NOTE = {'pt': NOTE_PT, 'en': NOTE_EN}


def render_cards(lang, today, off=OFF):
    """The six cards with the published verification, `off` as the off-cycle days and `today` fixed; -> {model: html}."""
    from streamlit.testing.v1 import AppTest

    script = f"""
import copy
import pandas as pd
import streamlit as st
from floodwatch import page_forecast as P, verification_summary as VS
daily = P.load_daily(P.daily_key())
acc = copy.deepcopy(VS.accuracy(daily, 'API', '30d'))
if VS.MULTI not in acc['models']:  # placeholder copied from GEFS, only so the card is drawn
    acc['models'][VS.MULTI] = copy.deepcopy(acc['models']['GEFS'])
P.accuracy_cards(daily, 'API', acc, 'Consenso', off_cycle={off!r}, today=pd.Timestamp('{today}'))
"""
    at = AppTest.from_string(script, default_timeout=120)
    at.session_state['lang'] = lang
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    cards = [m.value for m in at.markdown if 'class="card"' in m.value]
    return {html.split('font-size:.82rem">', 1)[1].split('<', 1)[0].strip(): html for html in cards}  # by card title


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_cards_show_the_note_before_the_date(lang):
    cards = render_cards(lang, '2026-12-11')
    multi = 'Consenso multimodelo' if lang == 'pt' else 'Multi-model consensus'
    assert NOTE[lang]['GEFS'] in cards['GEFS']
    assert NOTE[lang]['GEFS'] in cards[multi]  # the multi-model consensus uses GEFS
    assert NOTE[lang]['ECMWF ENS'] in cards['ECMWF ENS']
    consensus = 'Consenso' if lang == 'pt' else 'Consensus'
    for m in (consensus, 'ECMWF', 'GFS'):  # deterministic cards: no note
        assert 'ciclo' not in cards[m] and 'cycle' not in cards[m]


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_cards_drop_each_note_after_its_own_date(lang):
    cards = render_cards(lang, '2027-01-07')  # after 6 Jan (ECMWF ENS), before 8 Jan (GEFS)
    assert NOTE[lang]['GEFS'] in cards['GEFS'] and NOTE[lang]['ECMWF ENS'] not in cards['ECMWF ENS']
    cards = render_cards(lang, '2027-01-09')
    assert all('ciclo' not in h and 'cycle' not in h for h in cards.values())


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_the_note_changes_nothing_else_on_the_card(lang):
    with_note, without = render_cards(lang, '2026-12-11'), render_cards(lang, '2026-12-11', off={})
    assert set(with_note) == set(without)
    for m, html in with_note.items():
        note_free = html.replace(
            f'<div class="note" style="font-size:.68rem;line-height:1.2;margin-top:2px">{NOTE[lang].get(m, "")}</div>',
            '',
        )
        if m in ('GEFS', 'ECMWF ENS'):
            assert note_free == without[m]


def test_neutral_wording_when_an_earlier_run_is_in_the_window(monkeypatch):
    from floodwatch import page_forecast as P

    off = {'ECMWF ENS': [{'issue_day': '2026-12-03', 'init': '2026-12-03T06:00:00+00:00', 'later': False}]}
    neutral_pt = 'Até 02/01, parte dos dias usou um ciclo ECMWF ENS diferente do dos outros modelos.'
    neutral_en = 'Until 02 Jan, some days used a different ECMWF ENS cycle from the other models.'
    for lang, text in (('pt', neutral_pt), ('en', neutral_en)):
        monkeypatch.setattr(P.T, 'tr', lambda pt, en, lang=lang: pt if lang == 'pt' else en)
        assert P.off_cycle_text('ECMWF ENS', off, pd.Timestamp('2026-12-11')) == text
    assert P.off_cycle_text('GFS', off, pd.Timestamp('2026-12-11')) == ''
