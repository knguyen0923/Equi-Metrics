# Data bug: race and horse ids misaligned with result rows

**Found:** 2026-12-06, during Phase 5 (text-to-SQL) review
**Status:** documented, not fixed. The fix needs the original raw export
(`racingapidata.csv`, in the project's Google Drive), a data rebuild and a
retrain. Only the already-affected `ml-models/clean_data.csv` is on disk.

## Symptom

`race_key` (race id + date) does not identify one race. In the shipped
test data, 71% of race keys mix runners from several courses, e.g. key
`rac_11851320_2026-04-11` holds runners labelled Morphettville, Nakayama and
Randwick, and 353 of 1,770 keys have more than one winner. Horses' histories
don't hang together either: one well-known Irish chaser appears in Sharjah,
Southwell, Morphettville and Nakayama, with a different trainer each time.

## Root cause

A row-alignment bug in `Equi_Metrics.ipynb`:

1. **Cell 35** builds `model_df` from the CSV in its original row order, so
   `model_df`'s index is the CSV row number.
2. **Cell 62** reloads the CSV as `df`, then
   `df = df.sort_values("race_date").reset_index(drop=True)`, so `df`'s
   index now means "position in date order".
3. **Cell 88** adds the ids to `model_df` with
   `model_df[col] = df.loc[model_df.index, col]` for `race_race_id` and
   `runner_horse_id`. The two indexes now refer to different orders, so each
   row receives the ids of a different row (usually a nearby one, since the
   raw export is roughly chronological).

Everything joined on those ids then inherited the mistake:

| Column(s) | Source | On each row it describes |
|---|---|---|
| race attributes (course, going, class, surface, distance), jockey, trainer, age, sex, weight, draw, headgear, OR/RPR/TSR, odds, finishing position | the original row (cell 35) | **the right runner** |
| `race_race_id`, `runner_horse_id` | cell 88 | another row |
| `runner_horse` | looked up from the horse id (cell 92) | another row's horse |
| `race_date` | merged on the ids (cell 101) | another row (often the same day) |
| sire/dam/damsire stats, `pedigree_score` | merged on the ids (cell 88) | another row's horse |
| `horse_elo_before` and Elo derivatives | Elo replayed over races grouped by the wrong ids, with the wrong horses | wrong |
| `or_rank`, `rpr_rank`, `tsr_rank`, `elo_rank`, `horse_elo_rank`, `horse_elo_vs_race_avg` | ranked within the wrong race-id groups | wrong |

## Evidence

`backend/scripts/check_data_alignment.py` groups runners two ways. If the race
ids were right, finishing positions within a race would run 1..n:

| Data | Grouped by | Groups | Positions run 1..n | Exactly one winner |
|---|---|---|---|---|
| raw `clean_data.csv` (118k rows) | race id + date | 15,347 | 9.0% | 48.3% |
| raw `clean_data.csv` | date, course, distance, class, going | 9,278 | **78.2%** | 80.0% |
| shipped `test_races.csv` | race id + date | 1,770 | 14.6% | 80.1% |

In the Morphettville example, one real race's positions 1–16 are spread
across three race ids (positions 1–4 and 11–16 on one, 5–9 on another, 10 on
a third).

## Impact

- **The model.** Within-race ranks and Elo carry about 46% of the
  XGBRanker's total gain (`rpr_rank` is its top feature), and all of them
  were computed over wrong groups. Pedigree (about 4%) belongs to the wrong
  horses. Odds and the runner's own ratings (about 42%) are correct, which is
  probably why the model still beats random. Its reported metrics, the Phase
  0–1 benchmark and the market-favourite baseline all use the same
  `race_key` groups, so they measure "rank within a mixed group", not
  "predict a race".
- **The app.** The historical race picker shows mixed groups as races. Horse
  names next to a result row are usually not the horse that ran, and a
  horse's profile (Elo, pedigree, form) in the custom race builder comes
  from mixed rows.
- **LLM phases 2–5.** Unaffected in mechanism (they check claims against
  the same data), but the facts they cite inherit the problem.

## Fix plan

1. Copy the original `racingapidata.csv` into `ml-models/` (gitignored).
2. Rebuild the training table without index-based joins: select the ids in
   cell 35 together with the features, so they never leave their row. Key a
   race on `(race_race_id, race_date)` and check that it's now clean with
   `check_data_alignment.py`. If the API's race ids are themselves unique,
   positions should run 1..n for nearly every race. If not, key on
   `(race_race_id, race_date, race_course)`.
3. Recompute Elo (chronological replay over the true races), the pedigree
   joins and every within-race rank.
4. Retrain XGBRanker with the notebook's settings and the same chronological
   80/20 split, re-export `final_xgbranker.json`, and rebuild
   `app/ml/data/` with `scripts/build_ml_data.py`.
5. Re-run `scripts/eval_ranker.py` (and optionally the Phase 1 benchmark) and
   record old vs new metrics. Expect the headline numbers to change; the old
   ones were measured on mixed groups.
6. While retraining, drop `runner_rpr`, `runner_tsr` and their ranks: they
   are earned in the race being predicted (see the Phase 0 notes in
   `ROADMAP.md`).
