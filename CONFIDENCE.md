# How Prism calculates answer confidence

The confidence shown next to every answer is a number from 0 to 100, rounded to one decimal place. The same number is stored with the generation, returned by the API as `confidence_score`, averaged in analytics and drawn in the Workspace.

## Step 1: verify each claim

The answer is split into claims. Each claim is compared with the retrieved passages:

1. Lexical screening measures how much of the claim's content is found in the best passage (the "source overlap").
2. A claim that matches well, with no wrong numbers and no negation mismatch, is `supported`.
3. Every other claim that shares at least some words with a passage is sent, with up to three candidate passages, to a language model that must answer `supported`, `contradicted`, `insufficient`, `conflicting` or `ambiguous`.
4. A `supported` or `contradicted` verdict is only accepted when the model quotes a sentence that really exists, word for word, in the passage it cites. Otherwise the verdict is ignored.
5. If the model fails, times out or returns something unusable, the lexical result is kept. A claim that was uncertain stays uncertain.

Each claim ends with a `label` (supported, uncertain or unsupported) and a finer `verdict` (supported, contradicted, unverifiable, conflicting, ambiguous or uncertain).

## Step 2: give each claim a support weight

| Claim outcome | Weight |
| --- | --- |
| Verified by the model with a real quote | 1 |
| Supported by lexical screening only | its measured source overlap (0.6 to 1) |
| Uncertain, not resolved | its measured source overlap (below 0.6) |
| Unverifiable, conflicting, ambiguous | 0 |
| Contradicted | -1 |

## Step 3: combine support with retrieval relevance

```
claim_support      = max(0, sum of weights) / number of claims
evidence_relevance = average retrieval score of the passages backing the claims with a positive weight,
                     weighted by those claim weights
confidence         = claim_support x evidence_relevance x 100
```

- Retrieval score is the reranker probability (or cosine similarity when the reranker is disabled), clipped to 0 to 1.
- A contradicted claim cancels one supported claim.
- Relevant passages cannot lift the score on their own: if no claim is backed by the evidence, the score is 0 however relevant the documents look.
- No weight is tuned by hand. Every number comes from a measured quantity or a verified outcome.

## Special cases

- Abstentions ("the context does not contain...") score 0.
- If verification produced no claims, the score is 0 and `confidence_details.basis` is `unverified`.
- The early `retrieval` stream event carries retrieval relevance only (`confidence_basis: "retrieval"`). The Workspace does not show it. The final value arrives in the `done` event.

## What is and is not calibrated

The formula is derived, not fitted. It is monotonic and bounded, but it has not been fitted to ground-truth outcomes. To check it, run `python -m eval.evaluate` from the `backend` folder and compare the mean confidence of correct answers with that of the other answers in `eval/report.md`. A gap means the score discriminates. If you want probabilities that match observed accuracy, the next step is to fit a Platt or isotonic mapping on the evaluation results.

## Known limits

- Claims that lexical screening marks as supported are not re-checked by the model, apart from the negation and number guards.
- Claims with no word overlap at all with any passage are not sent to the model and stay `unverifiable`.
- At most 8 claims per answer are sent to the model.