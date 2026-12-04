# Split-municipality audit

## Scope

This audit covers municipality records in every imported Chamber and Senate
election. It links each applicable election to the official college-boundary
instrument and evaluates whether electoral-college fragments reconstruct a
plausible municipality total.

The legal corpus contains 27 principal post-war national electoral acts,
boundary instruments, territorial amendments, and official corrections. It
includes the 1948 Senate boundary table and correction, the 1956 Chamber and
1963/1991 Senate changes, the corrected 1993 Chamber and Senate college
decrees, and the 2017 and 2020 boundary decrees. The API downloads the official
Gazzetta Ufficiale sources and records a SHA-256 digest for every file.

Territorial versions are separate from electoral-law versions. The complete
period table and clickable official sources are in
[District-map versions](DISTRICT_MAP_VERSIONS.md) and are returned by
`/api/v1/legal/district-maps`.

## Municipality and college normalisation

The importer recognises:

- named fragments such as `Roma - Appio Latino`;
- centre and directional labels such as `Messina centro storico`,
  `Firenze Nord`, and `Palermo Sud`;
- Arabic- or Roman-numbered and zonal labels;
- official `Municipio` and `Quartiere` labels; and
- explicit archive markers such as `Parte di Comune TARANTO`,
  `PARTE DI COMUNE DI ROMA`, and `parte del comune di Trieste`.

The canonical municipality is stored in `COMUNE`. The electoral subdivision
is retained in `COLLEGIO`. Historical aliases for `collegio`, `coll`, and the
full uninominal and plurinominal field names are supported.

## Validation method

For each municipality, election, source file, result type and college, the
audit takes electors and voters once and sums result votes across parties or
candidates. It then sums the college fragments to municipality level. The best
complete result layer is selected for each election.

The selected row is first compared with the other chamber on the same election
date when that municipality result has voter data. If no same-date comparison
exists, the audit uses the closest earlier and later elections of the same
chamber. The default tolerance is 35 per cent, so each selected voter ratio
must lie within 0.65-1.35. The electorate comparison follows the same priority.
An election is:

- `invalid` when votes exceed electors by more than 2%, voters exceed electors
  by more than 1%, or votes exceed voters by more than 2%;
- `warning` when votes/electors fall outside 0.20-1.02, the electorate is
  outside 0.65-1.35 of the selected reference, or the preferred same-date or
  fallback adjacent voter ratio falls outside the configured tolerance;
- `insufficient_data` when the source omits the required electorate/voter data
  or no same-date or adjacent voter reference is available; and
- `pass` otherwise.

The comparison is a sense check. It does not replace legal-boundary research
or silently alter an anomalous official source row.

## Direct Ministry-page verification

The strongest operational check is the municipality result page published by
the Ministry. The API therefore provides two complementary endpoints:

- `POST /api/v1/history/audit/official-municipality-page` compares one page;
- `POST /api/v1/history/audit/official-municipality-pages` first aggregates a
  set of pages when the municipality is divided among several colleges.

Both endpoints compare electors, voters, valid votes, and party-level votes.
The multi-page endpoint requires the same chamber, election date,
municipality, province, region, and constituency on every page. Its default
relative tolerance is zero. Each page is retained as a source URL in the
response, and `store=true` saves the parsed snapshot in the local database.

Page labels are canonicalised before comparison, so the pieces of a split city
are reunited even when the website labels them inconsistently. Rome's 1994
Chamber pages, for example, are labelled `Roma centro`, `Roma - Trieste`,
`Parte di Comune ROMA`, and `PARTE DI COMUNE DI ROMA`; all are compared as
`ROMA`. The response lists each piece under `componenti` with its original
label and the website level codes (`lev2` is the college number in the
1994-2001 Chamber, the same numbering as Legislative Decree 536/1993).

Chamber pages for 1994-2001 publish the constituency but no province or region.
The constituency then identifies the municipality, and local rows are matched
on `constituency`. A page with no province, region, or constituency is rejected
because its municipality name alone does not establish a safe match.

Names alone do not identify a municipality. The 1958 Chamber archive has two
municipalities called BRIONE. The [Brescia page](https://elezionistorico.interno.gov.it/index.php?tpel=C&dtel=25/05/1958&tpa=I&tpe=C&lev0=0&levsut0=0&lev1=6&levsut1=1&lev2=15&levsut2=2&levsut3=3&ne1=6&ne2=15&es0=S&es1=S&es2=S&es3=N&ms=S&ne3=150270&lev3=270)
reports 334 electors, 304 voters, and 296 valid list votes. The
[Trento page](https://elezionistorico.interno.gov.it/index.php?tpel=C&dtel=25/05/1958&tpa=I&tpe=C&lev0=0&levsut0=0&lev1=8&levsut1=1&lev2=83&levsut2=2&levsut3=3&ne1=8&ne2=83&es0=S&es1=S&es2=S&es3=N&ms=S&ne3=830270&lev3=270)
reports 164, 162, and 162 respectively. The live API comparison matched all
10 Brescia party totals and all 11 Trento party totals exactly. Official checks
are keyed by province and municipality (or by
region, then constituency, when the page has no province), so saving one cannot
overwrite the other. CASTRO in LOMBARDIA 2 and CASTRO in PUGLIA are stored as
`c:lombardia_2|castro` and `c:puglia|castro`. The municipality audit accepts
`circoscrizione` alongside `provincia` or `regione`; rows matching either are
included, so `comune=ROMA&provincia=ROMA&circoscrizione=LAZIO 1` covers the
1994-2001 Chamber rows, which have no province. Use `provincia=BRESCIA` or `provincia=TRENTO` in the
municipality audit. These 1958 Chamber pages do not publish a region, so that
field remains unknown rather than being inferred from a present-day map.

For Rome in the 1958 Chamber election, the single municipality page matches
the Open Data reconstruction exactly: 1,243,752 electors, 1,183,771 voters,
1,160,923 valid list votes, and all 13 party totals.

For Rome in the 1958 Senate election, the archive exposes eight municipality
pages under `ROMA I` to `ROMA VIII`. Their aggregate also matches exactly:
1,131,128 electors, 1,069,618 voters, 1,032,267 valid votes, and all 10 party
totals. The original temporal audit labelled this row `warning` against the
uncorrected 1953 summary. After applying the complete 1953 official page set,
the 1958 row passes the adjacent-election check as well.

Validation evidence is therefore interpreted in this order:

1. an exact match with the complete set of Ministry municipality pages;
2. consistency with the applicable legal district map; and
3. proportionality to the other chamber on the same date, falling back to the
   previous and following same-chamber elections, as a diagnostic sense check.

For uncertain historical names or administrative changes, the audit may also
be cross-checked against the [Elesh municipal-history database](http://www.elesh.it/storiacomuni/cercacomuni.asp),
which describes its records as derived from ISTAT and Agenzia delle Entrate
data. This is a secondary identification aid; Gazzetta Ufficiale and Ministry
election files remain the authoritative electoral sources.

## Matching a website page with Open Data

The two sources often write the same place differently. A website page and the
local Open Data rows are matched on the most specific geographic level both
publish (province, else region, else constituency), compared after
normalisation: apostrophes and spacing are ignored (`REGGIO NELL' EMILIA`),
bilingual labels compare by their Italian part (`TRENTINO-ALTO ADIGE/SUDTIROL`,
whose German part Open Data stores garbled), and recorded alternative names
are merged (`REGGIO NELL'EMILIA`/`REGGIO EMILIA`, `REGGIO DI CALABRIA`/`REGGIO
CALABRIA`, `ABRUZZI`/`ABRUZZO`). A source that leaves the province empty, as
Open Data does for the 2024 Liguria regional election, is matched on its
region. Municipality aliases (`IONADI`/`JONADI`) are searched under every
stored spelling. They include Open Data misspellings (`CAMOSAMIERO` for
Camposampiero, European 1999) and the eleven Trentino-Alto Adige names that the
2018 Chamber and Senate files garble (Ö printed as Í, Ü as `_`, È as `+`:
`LUSON/L_SEN`, `S+N JAN DI FASSA`).

A unit stored under two URL forms is one page: pages that share their `lev`
and `ne` unit codes are counted once. The Senate 1948 and 1953 crawls had kept
each Rome college page twice.

Totals are compared like with like. On a page with two ballots (list vote and
president, mayor or single-member candidate) the valid-votes check compares
the summed list votes with the summed local list votes, not the sum of both
page totals; `voti_validi_base` records which basis was used. Lists whose names
differ only by abbreviation (`FED.DEI VERDI` and `FEDERAZIONE DEI VERDI`,
`LEGA D'AZIONE MERID.` and `LEGA D'AZIONE MERIDIONALE`) are paired one to one
and marked `abbinamento = abbreviation`, so a real vote difference appears as a
difference instead of as two missing lists. The same pairing accepts the other
ways Open Data shortens a name the website prints in full: an HTML entity left
in the text (`PAS - FLB&LT`, Senate 2013), a name cut at a field limit
(`CAMPANIA POPOLARE - GIULIANO GRANATO` for `... GRANATO PRESIDENTE`, regional
2025; `... CIVICA AIELL`, regional 2020), a shortened name whose words start
the words of the full name in order (`FED.VERDI-CIVICA` for `FEDERAZIONE DEI
VERDI-CIVICA`, regional 2010), and an acronym (`PCI` for `PARTITO COMUNISTA
ITALIANO`, regional 2019). A shortened name needs at least three words.

Candidate and preference files (`CandidDiLista`, `CandidatiLista`,
`Preferenze`, ...) repeat a list's total on every candidate row, so they never
supply list votes: they are skipped at import and ranked last when a
municipality's layer is chosen. Regional 2020 had stored them next to the
`Scrutini` files for Toscana, Veneto, Campania, Puglia and Liguria, and the
layer choice preferred them for their larger totals, counting list votes up to
nine times.

`app/source_corrections.py` holds documented rows that a source repeats. The
only entry is Senate 1983: the Open Data file prints the PSDI row twice, with
the same votes, for every municipality of the Abruzzo colleges Avezzano,
Lanciano-Vasto and Teramo (145 municipalities), while the website shows it
once. The import keeps the first copy only.

`python scripts/apply_source_corrections.py` applies both rules to a database
imported earlier: it removes the normalised rows of preference files and the
documented repeated copies, keeping the raw `archive_rows`. It reports only
unless given `--write`.

`app/label_corrections.py` holds documented corrections of labels that are
wrong in a way canonicalisation cannot catch, because the wrong label is itself
a real municipality or a placeholder. Cortenuova (Bergamo) is printed as
CORTENOVA in college 19 of the 1993 Chamber decree and copied by the 1996 and
2001 sources; rows and pages of that college are counted as Cortenuova. The
1994 Chamber proportional file labels Alagna Valsesia (Cossato college) as
`XXXXX`; its electors, voters and list votes are the website's Alagna figures.

## Checking completeness and re-verifying

`python scripts/check_completeness.py` reports, read-only, whether every Open
Data archive is imported, every election reconciled, every municipality
verified (separating stale queue entries from real gaps), and whether split
municipalities have the pieces the law assigns.

`python scripts/reverify_from_snapshots.py` re-runs the verification on the
website pages already stored, applying the current rules without contacting
the website. It reports the changes by default and stores them only with
`--write`; `--only-flagged` limits it to results that are not exact matches.

## Completeness of a municipality reconstruction

Each official verification now records whether the reconstruction is complete
(`completezza`) and why not (`completezza_motivi`):

1. piece match: website pieces equal the Open Data pieces exactly
   (`stato = exact_match`);
2. college closure: every college page that a piece belongs to equals the sum
   of its municipality pages (`verifica_chiusura_collegi`, see
   `official_parent_closures`);
3. legal piece count: the colleges of the pieces equal the colleges the
   decree assigns (`verifica_conteggio_legale`, from the registry in
   [District-map versions](DISTRICT_MAP_VERSIONS.md)); `not_available` where no
   registry covers the election.

A reconstruction is `complete` only when 1 and 2 pass, the legal count does not
contradict them, and the page set was declared complete.

The registry exposed these source problems in the 1994 Chamber election:

- Palermo has six colleges (9-14), and Open Data has six pieces in 1996 and
  2001. In 1994 the piece in college 9 ("Palermo - Capaci") is missing both
  from the website crawl and from the proportional file
  (`camera-19940327_Proporzionale.txt`), so Palermo's party-vote layer covers
  five pieces and 485,548 electors. Only the candidate file has the piece, with
  566,075 electors (the whole city's electorate) against 62,113 voters; the
  1996 piece has 82,445 electors. The legal piece count reports `mismatch`.
- Reggio Calabria 1994: the website gives the two pieces 98,247 and 49,247
  electors (147,494 in all); Open Data gives the second piece 147,494, so the
  reconstruction (245,741) does not match the website and is reported as
  `mismatch` (1996: 149,161 for both pieces).
- Venice, Chamber 2001: the 1993 decree places part of Venice in college 6
  (San Dona di Piave), and the 1994 and 1996 website pages show it (9,162 and
  9,985 electors). In 2001 the piece is missing from both the website and Open
  Data, so Venice has three pieces and 242,334 electors; its Senate/Camera
  elector ratio rises from 0.898 (1996) to 0.933 (2001). The legal piece count
  reports `mismatch`.
- Cortenova and Cortenuova, Chamber 1996 and 2001: the decree misprints
  Cortenuova (Bergamo, Treviglio college 19) as CORTENOVA, and the 1996 and
  2001 website pages and Open Data copy the misprint. Two municipalities are
  therefore merged under CORTENOVA in those elections; in 1994 the website
  labels them correctly. The legal piece count reports `mismatch`
  (law: college 12; pages: 12 and 19).
- Rome's 1996 Senate/Camera elector ratio of 0.942 reported earlier omitted the
  Ciampino and Fiumicino pieces, labelled `parte del comune di Roma` in 1996.
  With all 24 pieces Rome has 2,307,090 Camera electors and a ratio of 0.885,
  against 0.880 nationally.

## Full-history result

The baseline adjacent-only run covered 28 historically split municipalities and 1,020
Chamber/Senate municipality-election rows. It reconstructed 277 elections from
more than one college fragment.

| Status | Rows |
|---|---:|
| Pass | 985 |
| Warning | 7 |
| Invalid | 1 |
| Insufficient data | 27 |

These counts are retained as a recorded baseline. Re-run the audit to produce
current counts under the same-date-first rule.

The invalid rows were:

| Municipality | Election | Parts | Electors | Voters | Result votes | Finding |
|---|---|---:|---:|---:|---:|---|
| Cagliari | Senate 1953 | 1 | 18,929 | 17,143 | 62,099 | Published result votes exceed both electorate and voters |

The raw 1948 and 1953 Senate Open Data rows contain seven Rome summary labels
and omit the `ROMA IV` electorate/voter component. The party and valid-vote
totals are complete. Aggregating the eight Ministry municipality pages restores
the missing metadata: 915,306 electors and 797,083 voters in 1948; 986,155
electors and 916,069 voters in 1953. The audit preserves the raw values in the
`*_open_data` fields and identifies the applied source as
`official_municipality_pages`.

The 27 insufficient-data rows arise where the selected source layer does not
publish municipality-level electors or voters, notably the 2006 Senate files.

## Rome result

Rome appears in 38 Chamber/Senate election checks: 37 pass after the official
page corrections and the 2006 Senate row has insufficient electorate and voter
metadata. The 2018 and 2022 rows reconstruct 11 and 7 Chamber parts, and 5 and
3 Senate parts, respectively. Their current status is determined by the
same-date other-chamber comparison.

## Reproduction

After importing the national history, request:

```text
GET /api/v1/history/audit/municipality?comune=ROMA
```

Use `category=camera` or `category=senato` for a single chamber. Set
`tolleranza_votanti` to change the default 0.35 threshold. The response includes
the comparison method, same-date or adjacent voter references, every component
total, ratio and status, `mappa_collegi_versione`, and all
`fonti_confini_urls` needed to review the result against the downloaded legal
corpus.
