"""Public logistics/industrial reference nodes (no supplier names, no private data).

Each node is a municipality-level public reference; the dashboard matches it to the
study units by municipality name. Nodes outside the corridor municipalities are shown
for context only and never receive a level.
"""

NODES = [
    {
        'municipality': 'Porto Alegre',
        'kind_pt': 'Capital · aeroporto e distribuição',
        'kind_en': 'State capital · airport and distribution',
        'route': 'BR-116 / BR-290',
    },
    {
        'municipality': 'Canoas',
        'kind_pt': 'Refinaria e polo industrial',
        'kind_en': 'Refinery and industrial hub',
        'route': 'BR-116 / BR-386',
    },
    {'municipality': 'Gravataí', 'kind_pt': 'Polo automotivo', 'kind_en': 'Automotive hub', 'route': 'BR-290'},
    {'municipality': 'Triunfo', 'kind_pt': 'Polo petroquímico', 'kind_en': 'Petrochemical complex', 'route': 'BR-386'},
    {
        'municipality': 'Caxias do Sul',
        'kind_pt': 'Polo metalmecânico e de autopeças',
        'kind_en': 'Metalworking and auto-parts hub',
        'route': 'BR-116',
    },
    {
        'municipality': 'Novo Hamburgo',
        'kind_pt': 'Polo industrial do Vale do Sinos',
        'kind_en': 'Sinos Valley industrial hub',
        'route': 'BR-116',
    },
    {
        'municipality': 'Lajeado',
        'kind_pt': 'Agroindústria do Vale do Taquari',
        'kind_en': 'Taquari Valley agribusiness',
        'route': 'BR-386',
    },
    {
        'municipality': 'Pelotas',
        'kind_pt': 'Ligação com o porto de Rio Grande',
        'kind_en': 'Link to the Port of Rio Grande',
        'route': 'BR-116',
    },
    {
        'municipality': 'Eldorado do Sul',
        'kind_pt': 'Acesso rodoviário à Região Metropolitana',
        'kind_en': 'Highway access to the Porto Alegre Metropolitan Region',
        'route': 'BR-290',
    },
    {
        'municipality': 'Uruguaiana',
        'kind_pt': 'Fronteira e aduana com a Argentina',
        'kind_en': 'Border crossing and customs with Argentina',
        'route': 'BR-290',
    },
]

# One sentence per level; operational and conservative.
ACTIONS_PT = {
    -1: 'Índice indisponível em parte do corredor: verificar a atualização dos dados.',
    0: 'Monitorar. Sem ação adicional.',
    1: 'Confirmar estoques de segurança e rotas alternativas para cargas críticas da região.',
    2: 'Acionar plano de contingência: antecipar ou reprogramar embarques e validar rota alternativa com o operador logístico.',
}

ACTIONS_EN = {
    -1: 'Index unavailable for part of the corridor: check the data update.',
    0: 'Monitor. No further action.',
    1: 'Confirm safety stocks and alternative routes for critical cargo in the region.',
    2: 'Activate the contingency plan: bring forward or reschedule shipments and confirm an alternative route with the logistics provider.',
}
