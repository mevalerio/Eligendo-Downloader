# Municipality results dataset

`scripts/export_municipality_dataset.py` writes the municipality-level results
of the Chamber, Senate, European, regional and municipal elections, taking the
Ministry of the Interior's historical-results website
(elezionistorico.interno.gov.it) as ground truth.

```powershell
.\.venv\Scripts\python.exe scripts\export_municipality_dataset.py               # all five categories
.\.venv\Scripts\python.exe scripts\export_municipality_dataset.py --category camera --out D:\exports
```

It opens the working database read-only and writes, to
`outputs/municipality-results/` by default:

| File | One row per |
|---|---|
| `municipalities_<category>.csv.gz` | municipality and election |
| `votes_<category>.csv.gz` | municipality, election, round and list or candidate |
| `manifest.json` | category: row counts by source, verification status and unit, and the Open Data rows skipped as possible duplicates |

The files are gzip-compressed UTF-8 CSV; pandas (`read_csv`) and R
(`readr::read_csv`) read them directly.

## Which figures are used

1. **Website.** Where the municipality's website pages were read and verified,
   every figure is the website's. A municipality the website splits into
   college pieces (Rome, Milan, Turin, Naples, ...) is recombined from its
   pieces, each piece counted once; a list appearing on several pieces is
   summed. The comparison with Open Data is kept alongside, never mixed in.
2. **Open Data fallback.** Where the website was not verified (for example the
   Valle d'Aosta and Trentino-Alto Adige Senate areas, Valle d'Aosta in the
   2022 Chamber, Sicily in the 2001 regional election, Brescia in the 2001
   Chamber), the Open Data figures are used, with the layer chosen and the
   fragments recombined by the rules the verification uses: list votes are
   preferred, and candidate or preference files never supply list votes.

An Open Data municipality is left out when the website has a municipality of
the same or nearly the same name, in the same election and area, whose Open
Data was not found: it is then most likely that municipality under a misspelt
label. Such rows are listed in the manifest
(`open_data_rows_skipped_as_possible_duplicates`) so they can be reviewed and
given a documented alias.

## Columns

Both files start with the place columns:

| Column | Meaning |
|---|---|
| `tipo_elezione` | `camera`, `senato`, `europee`, `regionali` or `comunali` |
| `data` | election date (ISO) |
| `regione`, `provincia`, `circoscrizione` | geography as the source publishes it; 1994-2001 Chamber pages publish only the constituency |
| `comune` | municipality name (website spelling where verified) |
| `chiave` | stable key: `p:<province>\|<municipality>`, else `r:<region>\|...`, else `c:<constituency>\|...` |
| `unita` | `comune`, or `fuori_sede` for the 2024 European off-site voting units the Open Data stores like municipalities |
| `fonte` | `website` or `open_data` |

`municipalities_<category>.csv.gz` then has:

| Column | Meaning |
|---|---|
| `pagine_ufficiali` | number of website pages (college pieces) recombined |
| `aventi_diritto`, `votanti` | electors and voters |
| `voti_validi` | valid votes on the compared ballot |
| `voti_validi_base` | `page_total`, or `sum_of_list` / `sum_of_candidate` where a page carries two ballots and the list (or candidate) votes are summed |
| `stato_verifica` | `exact_match`, `mismatch` (Open Data differs from the website), `local_data_missing` (no Open Data found), or `not_verified` (Open Data row, no website check) |
| `completezza`, `motivi_completezza` | whether the website pieces are the complete set the electoral law's college table requires (`legal_piece_count`) |
| `file_open_data` | Open Data file used, for fallback rows |

`votes_<category>.csv.gz` then has:

| Column | Meaning |
|---|---|
| `turno` | round (municipal ballots), empty for a single round |
| `tipo_risultato` | `list` or `candidate` |
| `soggetto` | list or candidate name as the source prints it |
| `voti` | votes |
| `quota` | share of the municipality's votes of the same type and round, recomputed from the votes (website percentages are per piece) |
| `seggi` | seats, where published |
| `voti_open_data` | Open Data votes for the same list, where it was compared |
| `stato_confronto` | `match`, `mismatch`, `missing_local` (list absent from Open Data), `not_compared`, or `not_verified` |

## Known limits

* Palermo (1994 Chamber, college 9) and Venezia (2001 Chamber, college 6)
  lack one college piece on the website and in the Open Data alike; their rows
  carry `completezza = incomplete` with reason `legal_piece_count`.
* Where `stato_verifica = mismatch`, the website figure is in the dataset and
  the Open Data error is visible in `voti_open_data`; the remaining cases are
  listed in `docs/SPLIT_MUNICIPALITY_AUDIT.md` (for example the 1996 Chamber
  elector counts of Modena and Pesaro-Urbino, and the Rome Senate 1948 and 1953
  electors, where the Open Data merges two colleges under one label).
* Referendums, provincial elections and the 1946 Constituent Assembly are not
  verified against the website and are not exported here.
