# Data sources and attribution

| Data | Provider | Use | Access / licence |
|---|---|---|---|
| MERGE daily rainfall (GPM-IMERG V07B final 1998–2024; IMERG late/early 2025–) | CPTEC/INPE | rainfall, PE, EDI | https://ftp.cptec.inpe.br/modelos/tempo/MERGE/GPM/DAILY/ (public; cite Rozante et al. 2010, CPTEC/INPE) |
| Atlas Digital de Desastres no Brasil, BD v1.1 (06/08/2026) | MIDR / Defesa Civil Nacional, CEPED-UFSC (S2iD records) | flood events 2013–2025 | https://atlasdigital.mdr.gov.br (public download) |
| Municipal boundaries (2022 mesh, intermediate quality) and names | IBGE | spatial unit | https://servicodados.ibge.gov.br (public) |
| SNV 202404A federal road network (BR-116, BR-386, BR-290) | DNIT | corridor municipalities, map | https://servicos.dnit.gov.br/dnitgeo (WFS, public) |
| Base Hidrográfica Ottocodificada Multiescalas 2017 5k, Ottobacias nível 6 | ANA | upstream basin of each municipality | https://metadados.snirh.gov.br (public; `geoft_bho_ach_otto_nivel_06.gpkg`) |
| HidroWeb river stage series (HidroInventario, HidroSerieHistorica) | ANA | river-level validation (extra) | http://telemetriaws1.ana.gov.br/ServiceANA.asmx (public web service) |
| ECMWF IFS and NOAA GFS deterministic forecasts | ECMWF, NOAA via Open-Meteo | forecast rainfall; past runs for the hindcast (§9.5) | https://open-meteo.com (CC BY 4.0; ECMWF open data licence) |
| Documented road impacts (2016–2024) | DNIT/PRF bulletins and Defesa Civil compiled in the preceding project | independent check only | `data/raw/road_impacts/` (source URLs inside) |
| ECMWF ENS (51 members until 2026-12-06) and NOAA GEFS (31 members) ensemble forecasts | ECMWF, NOAA via Open-Meteo | ensemble probabilities (§9.7; GEFS until 2026-12-09, ECMWF ENS until 2026-12-06, both as fallback since) | https://open-meteo.com (CC BY 4.0) |
| ECMWF ENS, 12 UTC run, total precipitation (`tp`), 50 perturbed members, since 2026-12-07 | ECMWF Open Data | ensemble probabilities (§9.7 note of 2026-12-07) | https://data.ecmwf.int/forecasts (CC BY 4.0); AWS mirror for older runs in the source check |
| NOAA GEFS, the issue day's 12 UTC run, 6-h total precipitation (APCP), 0.25° `pgrb2s` files, control + 30 members, since 2026-12-10 | NOAA / NCEP, NOAA Open Data Dissemination on AWS | ensemble probabilities (§9.7 note of 2026-12-10) | https://noaa-gefs-pds.s3.amazonaws.com (public, no key; NOAA open data) |
| S2iD report "Danos informados" (RS, flood COBRADEs, last 60 days) | MIDR / Defesa Civil Nacional | recent flood records for forecast verification | https://s2id.mi.gov.br/paginas/relatorios/ (public; blocks IPs outside Brazil) |
| Traffic accidents 2021–2025 (`datatran`), weather = water on the road | Polícia Rodoviária Federal | independent check (§9.9) | https://www.gov.br/prf/pt-br/acesso-a-informacao/dados-abertos/dados-abertos-da-prf (public; SHA-256 in `data/raw/prf/provenance.json`) |
| Rapid mapping activation EMSR720 (May 2024) | Copernicus Emergency Management Service | independent check (§9.9) | https://rapidmapping.emergency.copernicus.eu/EMSR720 (free, attribution required) |
| GloFAS v4.0 consolidated reanalysis, daily river discharge 1999–2025 | Copernicus EMS / ECMWF (EWDS dataset `cems-glofas-historical`) | benchmark (§9.8) | https://ewds.climate.copernicus.eu (free account; CEMS-FLOODS licence) |
| ERA5-Land hourly, volumetric soil water layers 1–3 at 00/06/12/18 UTC (daily value = mean of the four hours), 1999–2025 | Copernicus Climate Change Service / ECMWF (CDS dataset `reanalysis-era5-land`) | soil-moisture predictor (§9.11) | https://cds.climate.copernicus.eu (free account; CC BY 4.0) |
| Basemap | CARTO Positron, © OpenStreetMap contributors | map background | https://carto.com/basemaps (attribution shown on map) |
| PE / EDI / API implementation | `climate-indices` 3.0.0 (J. Adams) | indices | https://github.com/monocongo/climate_indices (BSD-3) |

Every downloaded file has a sibling `.http.json` with URL, download time, size and SHA-256.

## Portuguese names and identifiers

The repository is in English. Portuguese appears only in the dashboard's PT-BR translation strings, in the
third-party files under `data/raw/` (kept as received), and in the names and identifiers below.

Two files under `data/raw/` are not downloads:
- `reports/preliminary_reports.csv` is written by this project (filled by hand), so it is in English since
  2026-12-08: `date,municipality,type,source,url,note`, types `urban flooding`, `flash flood`, `riverine flood`.
  The reader also accepts the earlier Portuguese header (`municipio`, `tipo`, `fonte`, `observacao`) and types
  (`alagamento`, `enxurrada`, `inundação`, `cheia`).
- `road_impacts/impact_precision_review.csv` was compiled in the preceding project and is kept as received: its
  header is English; some labels and the quoted evidence are in Portuguese.
`tests/test_english_only.py` fails if Portuguese text appears anywhere else.

**Brazilian names, kept as they are:**

| Name | What it is |
|---|---|
| S2iD (Sistema Integrado de Informações sobre Desastres) | Federal disaster information system, where municipalities register disasters |
| Atlas Digital de Desastres no Brasil | Digital Atlas of Disasters in Brazil: the consolidated S2iD database |
| COBRADE (Classificação e Codificação Brasileira de Desastres) | Brazilian disaster classification code (12100 riverine flood, 12200 flash flood, 12300 urban flooding, 13214 intense rain) |
| "Danos informados" | "Reported damage": the S2iD report used for recent records |
| Defesa Civil | Civil Defence (municipal, state and national) |
| MIDR | Ministry of Integration and Regional Development, which runs S2iD |
| MERGE (CPTEC/INPE) | Daily gauge–satellite rainfall analysis of CPTEC, the weather and climate centre of INPE (National Institute for Space Research) |
| ANA, HidroWeb, BHO / Ottobacias | National Water and Sanitation Agency; its river-stage database; its Otto-coded river basins |
| IBGE | Brazilian Institute of Geography and Statistics (municipal boundaries and codes) |
| DNIT, SNV | Federal transport infrastructure department; its federal road network |
| PRF | Federal Highway Police (accident open data) |
| CEMADEN, SGB | National disaster monitoring and early warning centre; Geological Survey of Brazil |

Municipality, river and station names are kept in Portuguese. Official category labels are quoted as published,
with an English translation where they first appear (e.g. the PRF causes "Acumulo de água sobre o pavimento", water
accumulated on the pavement, and "Chuva", rain).

**Data identifiers kept in Portuguese** (renaming them would rewrite the forecast archive and the study tables):

| Identifier | Where | Meaning |
|---|---|---|
| `nome` | `units.csv`, `upstream_units.csv`, run folders (`municipal_levels.csv`), archive table `municipal` | municipality name |
| `source` = `'observado'` / `'previsão'` | run folders, archive tables `municipal` and `corridor` | observed / forecast row |
| `municipio`, `data`, `nivel_max_d-2_a_d`, `primeiro_dia_atencao_ate_7d_antes`, `status`, `episodio` | `road_check.csv`, `road_check_API.csv` | municipality, date, highest level from D−2 to D, earliest day at Watch or above in the 7 days before (negative = days before the impact), status, episode |
| `status` = `'avaliado'` / `'sem data ou município no corredor'` / `'fora do período (2013–2024)'` | same | evaluated / no date or municipality outside the corridors / outside the study period |
| `atencao`, `alerta`, `atencao_ou_alerta` | `level_lift.json`, `level_lift_API.json` | Watch, Warning, Watch or Warning |
| `Protocolo_S2iD`, `Nome_Municipio`, `Cod_Cobrade`, `Status` = `Reconhecido` / `Registro`; `Município` | `events.csv`, `events_2025.csv`; the S2iD export | S2iD protocol, municipality name, COBRADE code, status recognised / registered; municipality |
| `Codigo`, `Nome`, `RioNome`, `AreaDrenagem` | `ana_stations.csv` (ANA field names) | station code, station name, river name, drainage area (km²) |

Code identifiers (variable names, internal table columns, and the dashboard's URL parameters `?dia=`, `?abrir=`,
`?cen=`, `?ix=`) are not translated either: renaming the URL parameters would break shared links. `?ix=API` opens the
forecast and threshold-study pages on the API; without it they open on the EDI, the default index.

## References
1. Byun, H.-R.; Wilhite, D. A. (1999). Objective Quantification of Drought Severity and Duration. *Journal of Climate* 12(9):2747–2756. https://doi.org/10.1175/1520-0442(1999)012%3C2747:OQODSA%3E2.0.CO;2
2. Deo, R. C.; Byun, H.-R.; Adamowski, J. F.; Kim, D.-W. (2015). A Real-time Flood Monitoring Index Based on Daily Effective Precipitation… *Water Resources Management* 29(11):4075–4093. https://doi.org/10.1007/s11269-015-1046-3
3. Ramos Filho, G. M. et al. (2021). An improved rainfall-threshold approach for robust prediction and warning of flood and flash flood hazards. *Natural Hazards* 105(3):2409–2429. https://doi.org/10.1007/s11069-020-04405-x
4. Silva, J. R.; Nunes, A. B. (2012). Análise quantitativa de eventos extremos de precipitação para Bagé e sua relação com o El Niño [Quantitative analysis of extreme precipitation events in Bagé and their relation to El Niño]. ENPOS/UFPel.
5. Casa Civil/PR (2025). Nota Técnica nº 1/2025 – Cadastro de municípios suscetíveis a enxurradas e inundações [Technical note 1/2025: register of municipalities susceptible to flash floods and floods].
6. Collischonn, W. et al. (2025). The exceptional hydrological disaster of April–May 2024 in southern Brazil. *RBRH* 30. https://doi.org/10.1590/2318-0331.302520240119
7. Medeiros, M. S.; Fan, F. M.; Paiva, R. C. D. (2025). Emergency forecasts for water levels in the Guaíba River during the 2024 flood. *RBRH* 30. https://doi.org/10.1590/2318-0331.302520250025
8. Kohler, M. A.; Linsley, R. K. (1951). Predicting the runoff from storm rainfall. Research Paper 34, U.S. Weather Bureau.
9. ANA (2017). Base Hidrográfica Ottocodificada Multiescalas 2017 5k (BHO 2017 5k). Agência Nacional de Águas e Saneamento Básico.
10. Ferro, C. A. T.; Stephenson, D. B. (2011). Extremal Dependence Indices: Improved Verification Measures for Deterministic Forecasts of Rare Binary Events. *Weather and Forecasting* 26(5):699–713. https://doi.org/10.1175/WAF-D-10-05030.1
11. Richardson, D. S. (2000). Skill and relative economic value of the ECMWF ensemble prediction system. *Quarterly Journal of the Royal Meteorological Society* 126(563):649–667. https://doi.org/10.1002/qj.49712656313
12. Muñoz-Sabater, J. et al. (2021). ERA5-Land: a state-of-the-art global reanalysis dataset for land applications. *Earth System Science Data* 13:4349–4383. https://doi.org/10.5194/essd-13-4349-2021
13. Copernicus Emergency Management Service (2019, updated). River discharge and related historical data from the Global Flood Awareness System (GloFAS), v4.0. Early Warning Data Store. https://doi.org/10.24381/cds.a4fdd6b9
