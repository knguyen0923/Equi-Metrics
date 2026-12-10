### Equi-Metrics — horse race prediction app with a fact-checked LLM layer
*Personal project · Python, FastAPI, MongoDB, XGBoost, React, Vite, Stripe, Ollama, DuckDB*

- Took an XGBRanker from a training notebook to a full-stack app (FastAPI, MongoDB, React) with accounts, run history and Stripe billing, covered by 447 backend and 117 frontend tests in CI.
- Benchmarked direct LLM ranking against XGBRanker on 300 held-out races (3 runs each, schema-validated JSON): the LLM reached 15–16% top-1, at random-guess level and below the 38.5% market favorite, with under 1% invalid output.
- Built a race analyst agent that calls the model and race data as tools and fact-checks every claim (values and comparisons) against the dataset, cutting unsupported claims from 15.6% of generated claims to 0% of shown claims on a 50-race eval (40/40 hand-audited claims true).
- Shipped the fact-checked previews behind a feature flag, paid-tier gating and rate, concurrency and time limits, running on a local model at $0.
- Built a text-to-SQL agent over DuckDB that checks every query against the schema before it runs (33/33 planted invalid or unsafe queries caught), reaching 76.7% execution accuracy and 83.3% correct refusals on a 38-question eval with a local 9B model.
- Found and documented a row-alignment bug in the training data and a likely post-race rating leak (masking RPR/TSR dropped top-1 from 76.5% to 31.8%).
