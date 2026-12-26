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

## What this sample cannot show

- Each variant gets 9 runs: 3 cases with 3 runs each, so 36 chances to fix a defect. A
  difference of a few defects between two variants can be chance.
- The defects of one run are not independent: one review reads all 4 defects of a diff.
- The diffs are small, about 150 changed lines in one Python project. A large diff, where a
  lens per child could help, is not in the sample.
- A count of fixed defects does not show false findings, or changes that the worker made
  without need.
- A defect counts as fixed when its test passes. The test does not show that the self-review
  found it: a later step of the runbook can also find it.
- The other parts of `agents/issue-worker.md` name lens reviews and child agents too. The
  variants keep that text.
