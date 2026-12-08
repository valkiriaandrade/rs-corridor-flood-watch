"""The repository is in English; Portuguese is allowed only in the dashboard's PT-BR translation strings.

PT-BR translation strings are recognised by their position in the code, not by their content:
- the first argument of `tr(pt, en)` (also called as `T.tr`);
- the Portuguese side of a language test: `en_text if EN else pt_text`, `pt_text if lang == 'pt' else en_text`,
  `x if pt else y`, the same tests in `if` statements, and the statements after `if en: ... return`;
- a `(pt, en)` pair: a tuple of two strings whose second item is English;
- the value under a dict key 'pt' or ending in '_pt' (briefing.L, exposure.NODES);
- a value assigned to a name ending in `_PT` (e.g. WEEKDAYS_PT, ACTIONS_PT).

Third-party text quoted as received (official category labels, report titles, test samples of source files) is
allowed in a value assigned to a name ending in `_RAW` and in the OFFICIAL_TEXT list below.

Everything else is checked: comments, docstrings, other strings, Markdown, YAML, SQL, shell, CSV headers and JSON
in the processed data. Allowed everywhere: Brazilian proper names (RS municipalities from the IBGE list, agencies,
rivers, products, words in capitals such as ANA station names) and the data identifiers kept in Portuguese, as
whole quoted strings, backticked names or data keys (docs/data-sources.md, "Portuguese names and identifiers").
Files under data/raw/ are third-party source data kept as received and are not checked, nor is this file (its word
lists and samples are Portuguese on purpose).
"""

import ast
import csv
import io
import json
import re
import subprocess
import textwrap
import tokenize
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Letters that English text never needs; any left after removing proper names marks Portuguese.
ACCENTED = re.compile(r'[áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ]')
# Common Portuguese words with no English homograph in this repository's text.
PT_WORDS = (
    'nao não sao são está estão também então previsão previsões previsto prevista previstos previstas chuva chuvas '
    'chuvoso município municípios municipio municipios nível níveis atenção alerta alertas aviso avisos dados dia dias '
    'quando onde porque pelo pela pelos pelas para uma umas sem ainda já até após só há foi ser pode deve cada mais '
    'menos muito muita sobre entre seu sua seus suas isso este esta esse essa estes estas aqui agora hoje amanhã '
    'ontem semana mês ano anos observado observada observados observadas acumulado acumulada rodovia rodovias '
    'enchente enchentes inundação inundações limiar limiares corredor corredores arquivo arquivos erro falha falhou '
    'rodada rodadas modelo modelos regra regras registro registros evento eventos acerto perdido baixar executar '
    'rodar gerar gerado gerada salvar salvo lido lidos linha linhas coluna colunas tabela tabelas valor valores '
    'janela calculado calculada média mínimo máximo total do da dos das ou em no na nos nas de que se com'
).split()
PT_WORD = re.compile(
    r'(?<![\w.@/-])(' + '|'.join(sorted(map(re.escape, PT_WORDS), key=len, reverse=True)) + r')(?![\w/-])', re.I
)
# Short words that are also English, foreign-language fragments or code: only a sign of Portuguese next to another one.
WEAK = {
    'do',
    'da',
    'dos',
    'das',
    'ou',
    'em',
    'no',
    'na',
    'nos',
    'nas',
    'de',
    'que',
    'se',
    'com',
    'para',
    'sem',
    'uma',
    'dia',
    'ano',
    'total',
    'modelo',
    'evento',
    'valor',
    'linha',
    'ser',
    'foi',
    'erro',
}

# Brazilian proper names kept as they are (besides the IBGE municipality list).
PROPER_NAMES = [
    'Rio Grande do Sul',
    'Defesa Civil',
    'Atlas Digital de Desastres no Brasil',
    'Atlas Digital de Desastres',
    'Sistema Integrado de Informações sobre Desastres',
    'Polícia Rodoviária Federal',
    'Departamento Nacional de Infraestrutura de Transportes',
    'Agência Nacional de Águas e Saneamento Básico',
    'Instituto Brasileiro de Geografia e Estatística',
    'Centro de Previsão de Tempo e Estudos Climáticos',
    'Instituto Nacional de Pesquisas Espaciais',
    'Ministério da Integração e do Desenvolvimento Regional',
    'Serviço Geológico do Brasil',
    'Classificação e Codificação Brasileira de Desastres',
    'Centro Nacional de Monitoramento e Alertas de Desastres Naturais',
    'Sistema Nacional de Viação',
    'Brasília',
    'Guaíba',
    'Jacuí',
    'Taquari',
    'Caí',
    'Sinos',
    'Gravataí',
    'Uruguai',
    'Pelotas',
    'Ibicuí',
    'Taquari-Antas',
    'Vale do Taquari',
    'Região Metropolitana',
    'Rio Uruguai',
    'Lagoa dos Patos',
    'Várzea',
    'São Paulo',
    'Base Hidrográfica Ottocodificada Multiescalas',
    'Ottobacias nível 6',
    'Sistema de Informações Hidrológicas',
]
# Third-party text quoted as received: official category labels and report titles (S2iD, COBRADE, PRF), an error
# page of the S2iD site, and titles of references in Portuguese (each followed by an English translation).
OFFICIAL_TEXT = [
    '12100 - Inundações',
    '12200 - Enxurradas',
    '12300 - Alagamentos',
    'Tempestade Local/Convectiva - Chuvas Intensas',
    'Relatório Gerencial - Danos informados',
    'Danos informados',
    'Secretaria Nacional de Proteção e Defesa Civil',
    'Acumulo de água sobre o pavimento',
    'Acesso bloqueado por localização geográfica',
    'Análise quantitativa de eventos extremos de precipitação para Bagé e sua relação com o El Niño',
    'Nota Técnica nº 1/2025 – Cadastro de municípios suscetíveis a enxurradas e inundações',
]
# Data identifiers kept in Portuguese (docs/data-sources.md, "Identifiers kept in Portuguese"), matched as whole
# quoted strings, backticked names or CSV/JSON keys only.
IDENTIFIERS = {
    'nome',
    'observado',
    'previsão',
    'municipio',
    'data',
    'nivel_max_d-2_a_d',
    'primeiro_dia_atencao_ate_7d_antes',
    'status',
    'episodio',
    'avaliado',
    'tipo',
    'tipo_en',
    'fonte',
    'observacao',
    'Protocolo_S2iD',
    'Nome_Municipio',
    'Cod_Cobrade',
    'Status',
    'Reconhecido',
    'Registro',
    'Codigo',
    'Nome',
    'RioNome',
    'AreaDrenagem',
    'Município',
    'atencao',
    'alerta',
    'atencao_ou_alerta',
    'alagamento',
    'enxurrada',
    'inundação',
    'sem data ou município no corredor',
    'fora do período (2013–2024)',
}

SKIP_DIRS = ('data/raw/', 'tests/test_english_only.py')
TEXT_SUFFIXES = {
    '.py',
    '.md',
    '.yml',
    '.yaml',
    '.toml',
    '.ini',
    '.cfg',
    '.txt',
    '.sql',
    '.sh',
    '.json',
    '.csv',
    '.geojson',
    '.cff',
    '.html',
    '.css',
    '',
}
DATA_SUFFIXES = {'.csv', '.json', '.geojson'}


@cache
def _names():
    """Proper names, longest first: RS municipalities (IBGE) plus the list above."""
    rows = json.loads((ROOT / 'data/raw/spatial/ibge_rs_municipios_nomes.json').read_text(encoding='utf-8'))
    names = {r['nome'] for r in rows} | set(PROPER_NAMES) | set(OFFICIAL_TEXT)
    return re.compile('|'.join(re.escape(n) for n in sorted(names, key=len, reverse=True)), re.I)


# Official labels that are also common words: allowed only quoted (PRF cause categories).
OFFICIAL_QUOTED = {'Chuva', 'Pista Escorregadia', 'Fenômenos da Natureza', 'Demais Fenômenos da natureza'}
QUOTED = IDENTIFIERS | OFFICIAL_QUOTED
QUOTED_ID = re.compile(r"""(['"`])(""" + '|'.join(re.escape(i) for i in sorted(QUOTED, key=len, reverse=True)) + r')\1')


def portuguese(text):
    """The Portuguese evidence in a piece of text, or '' when it reads as English."""
    t = QUOTED_ID.sub(' ', text)
    t = _names().sub(' ', t)
    t = re.sub(r'https?://\S+', ' ', t)
    t = re.sub(r'\b[A-ZÁÀÂÃÉÊÍÓÔÕÚÇ]{2,}\b', ' ', t)  # words in capitals: official names (ANA stations, rivers)
    acc = ACCENTED.findall(t)
    if acc:
        word = re.search(r'\w*[áàâãéêíóôõúçÁÀÂÃÉÊÍÓÔÕÚÇ]\w*', t).group(0)
        return word
    words = [w.lower() for w in PT_WORD.findall(t)]
    strong = [w for w in words if w not in WEAK]
    if strong:
        return strong[0]
    if len(words) >= 3 and len(words) >= 0.3 * max(1, len(re.findall(r'[A-Za-z]{2,}', t))):
        return ' '.join(words[:3])
    return ''


# ---------- Python: which string literals are PT-BR translation strings ----------


def _lang_test(node):
    """For a language test, which branch is Portuguese: 'body', 'orelse' or None (not a language test)."""
    if isinstance(node, ast.Name) and node.id in ('EN', 'en'):
        return 'orelse'
    if isinstance(node, ast.Name) and node.id in ('PT', 'pt'):
        return 'body'
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = _lang_test(node.operand)
        return {'body': 'orelse', 'orelse': 'body'}.get(inner)
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        sides = [node.left, *node.comparators]
        consts = [s.value for s in sides if isinstance(s, ast.Constant) and isinstance(s.value, str)]
        langish = any('lang' in ast.unparse(s).lower() for s in sides)
        if langish and consts and consts[0] in ('pt', 'en'):
            eq = isinstance(node.ops[0], ast.Eq)
            pt_when_true = (consts[0] == 'pt') == eq
            return 'body' if pt_when_true else 'orelse'
    return None


def _allowed_nodes(tree):
    """ids of AST nodes whose strings are PT-BR translation strings."""
    allowed = set()

    def mark(node):
        for n in ast.walk(node):
            allowed.add(id(n))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ''
            if name == 'tr' and node.args:
                mark(node.args[0])
        elif isinstance(node, ast.IfExp | ast.If):
            side = _lang_test(node.test)
            if side:
                branch = getattr(node, side)
                for b in branch if isinstance(branch, list) else [branch]:
                    mark(b)
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values, strict=True):
                if (
                    isinstance(k, ast.Constant)
                    and isinstance(k.value, str)
                    and (k.value == 'pt' or k.value.endswith('_pt'))
                ):
                    mark(v)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if any(n.upper().endswith(('_PT', '_RAW')) for n in names) and node.value is not None:
                mark(node.value)
        elif isinstance(node, ast.Tuple) and len(node.elts) == 2 and all(map(_is_text, node.elts)):
            if not portuguese(_text(node.elts[1])):
                mark(node.elts[0])
        # `if en: ... return` (no else): the statements after the `if` are the Portuguese side
        for field in ('body', 'orelse', 'finalbody'):
            stmts = getattr(node, field, None)
            if not isinstance(stmts, list):
                continue
            for i, st in enumerate(stmts):
                if (
                    isinstance(st, ast.If)
                    and not st.orelse
                    and _lang_test(st.test) == 'orelse'
                    and isinstance(st.body[-1], ast.Return | ast.Continue | ast.Raise)
                ):
                    for rest in stmts[i + 1 :]:
                        mark(rest)
    return allowed


def _is_text(node):
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)) or isinstance(node, ast.JoinedStr)


def _text(node):
    if isinstance(node, ast.Constant):
        return node.value
    return ''.join(v.value if isinstance(v, ast.Constant) else ' ' for v in node.values)


def _python_problems(path, src):
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT and (w := portuguese(tok.string)):
            out.append((tok.start[0], w, tok.string))
    tree = ast.parse(src)
    allowed = _allowed_nodes(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in allowed:
            if node.value in QUOTED:
                continue
            if w := portuguese(node.value):
                out.append((node.lineno, w, node.value[:120]))
    return out


def _data_problems(path, src):
    """Data files: CSV headers, and JSON keys and string values (notes, labels)."""
    out = []
    if path.suffix == '.csv':
        header = next(csv.reader(io.StringIO(src)), [])
        for col in header:
            if col not in IDENTIFIERS and (w := portuguese(col)):
                out.append((1, w, col))
        return out

    def walk(x, where):
        if isinstance(x, dict):
            for k, v in x.items():
                if k not in IDENTIFIERS and (w := portuguese(k)):
                    out.append((0, w, f'{where}/{k}'))
                walk(v, f'{where}/{k}')
        elif isinstance(x, list):
            for i, v in enumerate(x[:2000]):
                walk(v, f'{where}[{i}]')
        elif isinstance(x, str) and x not in QUOTED and (w := portuguese(x)):
            out.append((0, w, f'{where}: {x[:100]}'))

    walk(json.loads(src), '')
    return out


def _text_problems(path, src):
    return [(i, w, line.strip()[:120]) for i, line in enumerate(src.splitlines(), 1) if (w := portuguese(line))]


def problems():
    files = subprocess.run(['git', 'ls-files'], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split('\n')
    found = []
    for name in filter(None, files):
        path = ROOT / name
        if name.startswith(SKIP_DIRS) or path.suffix not in TEXT_SUFFIXES or not path.exists():
            continue
        if path.suffix == '' and path.name not in ('LICENSE',):
            continue
        src = path.read_text(encoding='utf-8')
        if path.suffix == '.py':
            rows = _python_problems(path, src)
        elif path.suffix in DATA_SUFFIXES:
            rows = _data_problems(path, src)
        else:
            rows = _text_problems(path, src)
        found += [f'{name}:{line}: {word!r} in {text!r}' for line, word, text in rows]
    return found


def test_detects_portuguese_and_allows_names_and_identifiers():
    assert portuguese('Chuva observada até o dia') == 'até'  # accents first
    assert portuguese('a previsão do modelo') == 'previsão'
    assert portuguese('nao ha dados para o dia') == 'nao'  # without accents: common words
    assert portuguese('rodar de novo se der erro') == 'rodar'
    assert portuguese('Floods in São Leopoldo and Porto Alegre (Defesa Civil, S2iD)') == ''
    assert portuguese("rows with source = 'observado' and column `nome`") == ''
    assert portuguese('a previsão') != '' and portuguese('observado no dia') != ''  # identifiers only when quoted
    assert portuguese('ANA station PASSO SÃO LOURENÇO on the Jacuí') == ''
    assert portuguese('Daily rain over the upstream basin, D+1 to D+7; no data, do not use (e.g. 1e-3)') == ''


def test_finds_translation_strings_by_position():
    src = textwrap.dedent(
        """\
        tr('Chuva prevista', 'Forecast rain')
        x = 'Watch' if EN else 'Atenção'
        y = 'Alerta' if lang == 'pt' else 'Warning'
        L = {'en': {'a': 'Rain'}, 'pt': {'a': 'Chuva'}}
        WEEK_PT = ['seg', 'sáb']
        HELP = ('dos eventos observados', 'of the observed events')
        NODE = {'kind_pt': 'Polo automotivo', 'kind_en': 'Automotive hub'}
        SAMPLE_RAW = 'UF;Município;Registro'
        def f(en):
            if en:
                return 'Rain'
            return 'Chuva'
        z = 'Chuva acumulada'  # comentário em português
        tr('Atenção', 'Atenção')
        PAIR = ('Chuva', 'Chuva prevista')
        """
    )
    found = _python_problems(Path('x.py'), src)
    # line 13: a comment and a plain string; 14 and 15: the English side of a translation is Portuguese
    assert [(line, w) for line, w, _ in found] == [(13, 'comentário'), (13, 'chuva'), (14, 'Atenção'), (15, 'chuva')]


def test_repository_is_english_outside_the_pt_br_strings():
    found = problems()
    assert not found, 'Portuguese text outside the PT-BR translation strings:\n' + '\n'.join(found[:200])
