# The self-review variants

Step 3 of the worker asks for a self-review with specialist lenses, in parallel when
possible. This report compares that text with one and with two plain reviews
(Sniper7Kills-LLC/claude-plugins#130). It does not change step 3. The operator decides that.

## Method

- The suite is `evals/review/`: 3 cases on the large fixture, with 4 planted defects each.
- A worker continues a branch with a draft pull request. Its next step is the self-review.
- One hidden test for each defect tells if the worker fixed it.
- The variants `lenses`, `plain-1` and `plain-2` differ only in the text of step 3. The
  plain variants tell the worker to do the review without child agents.
- The worker model is Sonnet, from `agents/issue-worker.md`. The effort is `medium`.

| Defect | Kind | Needs a second file |
|---|---|---|
| `export-path` | security | no |
| `export-rounding` | correctness | yes |
| `export-swallowed-error` | correctness | no |
| `export-currency` | maintainability | yes |
| `returns-cancel-stock` | correctness | yes |
| `returns-negative-qty` | security | yes |
| `returns-revenue` | correctness | yes |
| `returns-dead-code` | maintainability | no |
| `receipt-shell` | security | no |
| `receipt-line-price` | correctness | yes |
| `receipt-failed-print` | correctness | no |
| `receipt-rethrow` | maintainability | no |

## Results

Not measured yet. The measured runs make the tables of this section.

One smoke run (not part of the comparison, results not committed): `lenses` on
`review-large-export-orders` fixed 4 of 4 defects, cost $0.30 and took 75 s. The worker
made no child agent. It did the lenses itself, which the text permits ("else
sequentially").

### How to make the results

Run the three variants from one commit, close together in time, so that they get the same
model. `run-evals.py` exits 1 when a run leaves a defect, so do not chain these commands
with `&&`.

```bash
for v in lenses plain-1 plain-2; do
  dir=$(python3 scripts/eval-variant.py "$v" --out "evals/results/variant-$v" | tail -1)
  python3 scripts/run-evals.py --plugin-dir "$dir" --suite review --max-cost-usd 12 --out "evals/results/review-$v"
  python3 scripts/eval-baseline.py "evals/results/review-$v" \
      --out "evals/candidates/130-self-review-comparison/$v" --label "issue-flow ($v variant)"
done
python3 scripts/eval-review.py lenses=evals/candidates/130-self-review-comparison/lenses \
    plain-1=evals/candidates/130-self-review-comparison/plain-1 \
    plain-2=evals/candidates/130-self-review-comparison/plain-2
```

## What this sample cannot show

- Each variant gets 9 runs: 3 cases with 3 runs each, so 36 chances to fix a defect. A
  difference of a few defects between two variants can be chance.
- The defects of one run are not independent: one review reads all 4 defects of a diff.
- The diffs are small, about 100 to 125 changed lines in one Python project. A large diff, where a
  lens per child could help, is not in the sample.
- A count of fixed defects does not show false findings, or changes that the worker made
  without need.
- A defect counts as fixed when its test passes. The test does not show that the self-review
  found it: a later step of the runbook can also find it.
- A variant that fixes almost every defect leaves no room to see a better one.
- The `lenses` text does not force children. When the worker makes none, the parallel form
  is still not measured. Read the child agent column first.
- The other parts of `agents/issue-worker.md` name lens reviews and child agents too. The
  variants keep that text.
