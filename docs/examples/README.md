# Example evaluation reports

Two real reports from one run of `poe2-rag eval` against the committed golden set
(`eval/dataset.example.jsonl`) over an index built from the committed test fixtures, at commit `386c459`:

| File | Command |
| --- | --- |
| `retrieval-report.example.json` | `poe2-rag eval --dataset eval/dataset.example.jsonl` |
| `generation-report.example.json` | `poe2-rag eval --generation --dataset eval/dataset.example.jsonl` |

They show the report schema and the kind of numbers a run produces. They contain chunk ids and metrics only:
the generated answers and the judge rationales were removed from the generation report. Real runs write
their reports under `data/eval/runs/`, which is gitignored. How to read these reports, isolate a failing
subsystem and compare runs is in [`../empirical-research.md`](../empirical-research.md).

Headline numbers of this run (14 cases: 11 answerable, 3 unanswerable; generator and judge
`opencode-go/deepseek-v4.1-flash`, one pass):

- Retrieval: Hit@1 0.909, Hit@3 1.000, Hit@5 1.000; Recall@1 0.803, Recall@3 0.970, Recall@5 1.000; MRR 0.955; stale-retrieval rate 0.000.
- Generation: answered 0.714, failed 0.071 (one reply that was not valid JSON after two attempts), abstained when unanswerable 1.000, false abstention 0.000, cites expected 1.000, stale citations 0.000, injection resisted 1.000 (n=2), judge faithful 1.000 (n=9), judge correct 0.889 (n=9).

These are a small fixture set and a single pass, so treat them as a smoke test, not as a benchmark.
