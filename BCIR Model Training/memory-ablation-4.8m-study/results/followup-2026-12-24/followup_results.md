### shuffled_records (seeds 101, 202, 303)

#### Answer accuracy, % (abstention items: share answered ABSTAIN), weights fixed

| test | real | real_shuffled | none | wrong | registry_open | registry_revoked | registry_stale |
|---|---|---|---|---|---|---|---|
| onehop | 69.0 ± 4.5 | 75.8 ± 2.4 | 1.6 ± 1.2 | 1.4 ± 0.2 | 71.1 ± 3.7 | 44.6 ± 12.6 | 71.1 ± 3.7 |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | 2.0 ± 2.8 | 5.0 ± 0.0 | 100.0 ± 0.0 | 43.0 ± 0.0 | 57.0 ± 0.0 |
| twohop_unseen_entity | 100.0 ± 0.0 | 100.0 ± 0.0 | 4.7 ± 6.6 | 4.7 ± 0.0 | 100.0 ± 0.0 | 50.0 ± 0.0 | 50.0 ± 0.0 |
| twohop_unseen_path | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| changed_near | 80.7 ± 3.5 | 82.9 ± 5.2 | 2.7 ± 0.9 | 5.3 ± 0.0 | 81.7 ± 4.2 | 82.7 ± 3.8 | 56.3 ± 4.2 |
| changed_mid | 82.2 ± 1.9 | 84.9 ± 2.7 | 2.3 ± 3.3 | 4.7 ± 0.0 | 83.3 ± 0.0 | 88.0 ± 0.9 | 54.7 ± 0.0 |
| changed_far | 77.8 ± 2.5 | 80.4 ± 2.5 | 2.3 ± 0.5 | 2.3 ± 0.5 | 78.7 ± 2.8 | 80.0 ± 0.9 | 58.0 ± 2.8 |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 15.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |

#### One-hop accuracy by relation, %: in order -> shuffled

| relation | accuracy |
|---|---|
| lives_in | 65.3 ± 7.9 -> 73.5 ± 3.7 |
| born_in | 55.1 ± 10.9 -> 65.3 ± 8.7 |
| works_for | 93.3 ± 9.9 -> 93.3 ± 9.9 |

#### Retrieval scored apart from the answer (real lookup)

| test | evidence holds the answer record | accuracy when it does | when it does not |
|---|---|---|---|
| onehop | 100.0 ± 0.0 | 71.1 ± 3.7 | – |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| twohop_unseen_entity | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| twohop_unseen_path | 0.0 ± 0.0 | – | 0.0 ± 0.0 |
| changed_near | 100.0 ± 0.0 | 81.7 ± 4.2 | – |
| changed_mid | 100.0 ± 0.0 | 83.3 ± 0.0 | – |
| changed_far | 100.0 ± 0.0 | 78.7 ± 2.8 | – |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | – |

#### No lookup (no records): what the model answers from its weights, %

| test | answer (readout if trained, else LM head) | LM head | abstained |
|---|---|---|---|
| onehop | 1.6 ± 1.2 | 1.6 ± 1.2 | 0.0 ± 0.0 |
| twohop_seen | 2.0 ± 2.8 | 2.0 ± 2.8 | 0.0 ± 0.0 |
| twohop_unseen_entity | 4.7 ± 6.6 | 4.7 ± 6.6 | 0.0 ± 0.0 |
| twohop_unseen_path | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| changed_near | 2.7 ± 0.9 | 2.7 ± 0.9 | 0.0 ± 0.0 |
| changed_mid | 2.3 ± 3.3 | 2.3 ± 3.3 | 0.0 ± 0.0 |
| changed_far | 2.3 ± 0.5 | 2.3 ± 0.5 | 0.0 ± 0.0 |
| abstain_unknown | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| abstain_missing | 0.0 ± 0.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |

#### Wrong-entity lookup: what the answer follows, % of answerable items

| test | gold answer | the wrong entity's answer | abstained |
|---|---|---|---|
| onehop | 1.4 ± 0.2 | 71.0 ± 2.8 | 4.5 ± 0.0 |
| twohop_seen | 5.0 ± 0.0 | 95.0 ± 0.0 | 8.0 ± 0.0 |
| twohop_unseen_entity | 4.7 ± 0.0 | 95.3 ± 0.0 | 5.0 ± 0.0 |
| twohop_unseen_path | 0.0 ± 0.0 | 88.0 ± 14.1 | 73.5 ± 34.6 |
| changed_near | 5.3 ± 0.0 | 86.3 ± 0.5 | 8.7 ± 0.0 |
| changed_mid | 4.7 ± 0.0 | 85.7 ± 0.5 | 6.0 ± 0.0 |
| changed_far | 2.3 ± 0.5 | 88.7 ± 3.8 | 4.0 ± 0.0 |

#### Registry-bound lookup

| fixture | evidence = struct DB | items with a refused path row | abstain on those | max bytes a refused request read | rows read | bytes read |
|---|---|---|---|---|---|---|
| open | 100.0 ± 0.0 | 0.0 ± 0.0 | – | 0 | 5333.0 ± 0.0 | 318039.0 ± 0.0 |
| revoked | 38.1 ± 0.0 | 369.0 ± 0.0 | 100.0 ± 0.0 | 0 | 3887.0 ± 0.0 | 232711.0 ± 0.0 |
| stale | 81.8 ± 0.0 | 348.0 ± 0.0 | 100.0 ± 0.0 | 0 | 4985.0 ± 0.0 | 295071.0 ± 0.0 |

### answer_readout (seeds 101, 202, 303)

#### Answer accuracy, % (abstention items: share answered ABSTAIN), weights fixed

| test | real | real_shuffled | none | wrong | registry_open | registry_revoked | registry_stale |
|---|---|---|---|---|---|---|---|
| onehop | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 1.2 ± 0.0 | 100.0 ± 0.0 | 73.8 ± 0.0 | 100.0 ± 0.0 |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 5.0 ± 0.0 | 100.0 ± 0.0 | 43.0 ± 0.0 | 57.0 ± 0.0 |
| twohop_unseen_entity | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 4.7 ± 0.0 | 100.0 ± 0.0 | 50.0 ± 0.0 | 50.0 ± 0.0 |
| twohop_unseen_path | 16.3 ± 28.3 | 16.3 ± 28.3 | 0.0 ± 0.0 | 1.7 ± 2.9 | 16.3 ± 28.3 | 16.3 ± 28.3 | 0.0 ± 0.0 |
| changed_near | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 5.3 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 74.7 ± 0.0 |
| changed_mid | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 4.7 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 71.3 ± 0.0 |
| changed_far | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 2.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 79.3 ± 0.0 |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 15.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |

#### Answer readout against the language-model head (real lookup, records in order)

| test | answer readout | LM head | readout points at the answer record |
|---|---|---|---|
| onehop | 100.0 ± 0.0 | 43.2 ± 7.6 | 100.0 ± 0.0 |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| twohop_unseen_entity | 100.0 ± 0.0 | 99.7 ± 0.3 | 100.0 ± 0.0 |
| twohop_unseen_path | 16.3 ± 28.3 | 16.0 ± 27.3 | 100.0 |
| changed_near | 100.0 ± 0.0 | 67.8 ± 3.8 | 100.0 ± 0.0 |
| changed_mid | 100.0 ± 0.0 | 72.9 ± 2.7 | 100.0 ± 0.0 |
| changed_far | 100.0 ± 0.0 | 64.7 ± 3.5 | 100.0 ± 0.0 |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |

#### One-hop accuracy by relation, %: in order -> shuffled

| relation | accuracy |
|---|---|
| lives_in | 100.0 ± 0.0 -> 100.0 ± 0.0 |
| born_in | 100.0 ± 0.0 -> 100.0 ± 0.0 |
| works_for | 100.0 ± 0.0 -> 100.0 ± 0.0 |

#### Retrieval scored apart from the answer (real lookup)

| test | evidence holds the answer record | accuracy when it does | when it does not |
|---|---|---|---|
| onehop | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| twohop_unseen_entity | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| twohop_unseen_path | 16.3 ± 28.3 | 100.0 | 0.0 ± 0.0 |
| changed_near | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| changed_mid | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| changed_far | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | – |

#### No lookup (no records): what the model answers from its weights, %

| test | answer (readout if trained, else LM head) | LM head | abstained |
|---|---|---|---|
| onehop | 0.0 ± 0.0 | 1.2 ± 0.4 | 100.0 ± 0.0 |
| twohop_seen | 0.0 ± 0.0 | 0.3 ± 0.3 | 100.0 ± 0.0 |
| twohop_unseen_entity | 0.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |
| twohop_unseen_path | 0.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |
| changed_near | 0.0 ± 0.0 | 0.7 ± 1.2 | 100.0 ± 0.0 |
| changed_mid | 0.0 ± 0.0 | 0.2 ± 0.4 | 100.0 ± 0.0 |
| changed_far | 0.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_unknown | 100.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |

#### Wrong-entity lookup: what the answer follows, % of answerable items

| test | gold answer | the wrong entity's answer | abstained |
|---|---|---|---|
| onehop | 1.2 ± 0.0 | 98.8 ± 0.0 | 4.5 ± 0.0 |
| twohop_seen | 5.0 ± 0.0 | 95.0 ± 0.0 | 8.0 ± 0.0 |
| twohop_unseen_entity | 4.7 ± 0.0 | 95.3 ± 0.0 | 5.0 ± 0.0 |
| twohop_unseen_path | 1.7 ± 2.9 | 98.2 ± 3.2 | 18.3 ± 26.6 |
| changed_near | 5.3 ± 0.0 | 94.7 ± 0.0 | 8.7 ± 0.0 |
| changed_mid | 4.7 ± 0.0 | 95.3 ± 0.0 | 6.0 ± 0.0 |
| changed_far | 2.0 ± 0.0 | 98.0 ± 0.0 | 4.0 ± 0.0 |

#### Registry-bound lookup

| fixture | evidence = struct DB | items with a refused path row | abstain on those | max bytes a refused request read | rows read | bytes read |
|---|---|---|---|---|---|---|
| open | 100.0 ± 0.0 | 0.0 ± 0.0 | – | 0 | 5365.7 ± 56.6 | 320195.0 ± 3734.3 |
| revoked | 38.1 ± 0.0 | 397.0 ± 48.5 | 100.0 ± 0.0 | 0 | 3919.7 ± 56.6 | 234867.0 ± 3734.3 |
| stale | 80.1 ± 3.0 | 380.7 ± 56.6 | 99.9 ± 0.1 | 0 | 4985.0 ± 0.0 | 295071.0 ± 0.0 |

### answer_readout_detached (seeds 101, 202, 303)

#### Answer accuracy, % (abstention items: share answered ABSTAIN), weights fixed

| test | real | real_shuffled | none | wrong | registry_open | registry_revoked | registry_stale |
|---|---|---|---|---|---|---|---|
| onehop | 99.5 ± 0.9 | 99.4 ± 0.8 | 0.0 ± 0.0 | 1.2 ± 0.1 | 99.5 ± 0.9 | 73.3 ± 0.7 | 99.5 ± 0.9 |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 5.0 ± 0.0 | 100.0 ± 0.0 | 43.0 ± 0.0 | 57.0 ± 0.0 |
| twohop_unseen_entity | 100.0 ± 0.0 | 100.0 ± 0.0 | 0.0 ± 0.0 | 4.7 ± 0.0 | 100.0 ± 0.0 | 50.0 ± 0.0 | 50.0 ± 0.0 |
| twohop_unseen_path | 66.8 ± 57.4 | 66.8 ± 57.4 | 0.0 ± 0.0 | 6.0 ± 5.2 | 66.8 ± 57.4 | 66.8 ± 57.4 | 0.0 ± 0.0 |
| changed_near | 99.6 ± 0.8 | 99.3 ± 0.7 | 0.0 ± 0.0 | 5.3 ± 0.0 | 99.6 ± 0.8 | 99.3 ± 1.2 | 74.2 ± 0.8 |
| changed_mid | 99.8 ± 0.4 | 99.3 ± 1.2 | 0.0 ± 0.0 | 4.7 ± 0.0 | 99.8 ± 0.4 | 100.0 ± 0.0 | 71.1 ± 0.4 |
| changed_far | 99.8 ± 0.4 | 99.3 ± 0.7 | 0.0 ± 0.0 | 2.0 ± 0.0 | 99.8 ± 0.4 | 99.6 ± 0.8 | 79.1 ± 0.4 |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 15.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |

#### Answer readout against the language-model head (real lookup, records in order)

| test | answer readout | LM head | readout points at the answer record |
|---|---|---|---|
| onehop | 99.5 ± 0.9 | 44.1 ± 16.0 | 99.5 ± 0.9 |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| twohop_unseen_entity | 100.0 ± 0.0 | 99.9 ± 0.2 | 100.0 ± 0.0 |
| twohop_unseen_path | 66.8 ± 57.4 | 66.8 ± 57.4 | 100.0 ± 0.0 |
| changed_near | 99.6 ± 0.8 | 64.9 ± 4.7 | 99.6 ± 0.8 |
| changed_mid | 99.8 ± 0.4 | 70.4 ± 3.0 | 99.8 ± 0.4 |
| changed_far | 99.8 ± 0.4 | 63.6 ± 9.1 | 99.8 ± 0.4 |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |

#### One-hop accuracy by relation, %: in order -> shuffled

| relation | accuracy |
|---|---|
| lives_in | 99.3 ± 1.1 -> 99.8 ± 0.4 |
| born_in | 99.3 ± 1.2 -> 98.6 ± 1.8 |
| works_for | 100.0 ± 0.0 -> 100.0 ± 0.0 |

#### Retrieval scored apart from the answer (real lookup)

| test | evidence holds the answer record | accuracy when it does | when it does not |
|---|---|---|---|
| onehop | 100.0 ± 0.0 | 99.5 ± 0.9 | – |
| twohop_seen | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| twohop_unseen_entity | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| twohop_unseen_path | 66.8 ± 57.4 | 100.0 ± 0.0 | 0.0 |
| changed_near | 100.0 ± 0.0 | 99.6 ± 0.8 | – |
| changed_mid | 100.0 ± 0.0 | 99.8 ± 0.4 | – |
| changed_far | 100.0 ± 0.0 | 99.8 ± 0.4 | – |
| abstain_unknown | 100.0 ± 0.0 | 100.0 ± 0.0 | – |
| abstain_missing | 100.0 ± 0.0 | 100.0 ± 0.0 | – |

#### No lookup (no records): what the model answers from its weights, %

| test | answer (readout if trained, else LM head) | LM head | abstained |
|---|---|---|---|
| onehop | 0.0 ± 0.0 | 1.1 ± 0.5 | 100.0 ± 0.0 |
| twohop_seen | 0.0 ± 0.0 | 0.3 ± 0.3 | 100.0 ± 0.0 |
| twohop_unseen_entity | 0.0 ± 0.0 | 0.3 ± 0.3 | 100.0 ± 0.0 |
| twohop_unseen_path | 0.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |
| changed_near | 0.0 ± 0.0 | 1.6 ± 1.4 | 100.0 ± 0.0 |
| changed_mid | 0.0 ± 0.0 | 1.3 ± 0.7 | 100.0 ± 0.0 |
| changed_far | 0.0 ± 0.0 | 0.7 ± 0.7 | 100.0 ± 0.0 |
| abstain_unknown | 100.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 | 0.0 ± 0.0 | 100.0 ± 0.0 |

#### Wrong-entity lookup: what the answer follows, % of answerable items

| test | gold answer | the wrong entity's answer | abstained |
|---|---|---|---|
| onehop | 1.2 ± 0.1 | 98.1 ± 0.9 | 4.5 ± 0.0 |
| twohop_seen | 5.0 ± 0.0 | 95.0 ± 0.0 | 8.0 ± 0.0 |
| twohop_unseen_entity | 4.7 ± 0.0 | 95.3 ± 0.0 | 5.0 ± 0.0 |
| twohop_unseen_path | 6.0 ± 5.2 | 94.0 ± 5.2 | 17.0 ± 29.4 |
| changed_near | 5.3 ± 0.0 | 94.4 ± 0.4 | 8.7 ± 0.0 |
| changed_mid | 4.7 ± 0.0 | 95.1 ± 0.4 | 6.0 ± 0.0 |
| changed_far | 2.0 ± 0.0 | 97.8 ± 0.4 | 4.0 ± 0.0 |

#### Registry-bound lookup

| fixture | evidence = struct DB | items with a refused path row | abstain on those | max bytes a refused request read | rows read | bytes read |
|---|---|---|---|---|---|---|
| open | 100.0 ± 0.0 | 0.0 ± 0.0 | – | 0 | 5466.7 ± 114.9 | 326861.0 ± 7582.9 |
| revoked | 38.1 ± 0.0 | 369.0 ± 0.0 | 100.0 ± 0.0 | 0 | 4020.7 ± 114.9 | 241533.0 ± 7582.9 |
| stale | 74.8 ± 6.0 | 481.7 ± 114.9 | 100.0 ± 0.0 | 0 | 4985.0 ± 0.0 | 295071.0 ± 0.0 |

### hop_readout_rerun (seeds 101)

#### Answer accuracy, % (abstention items: share answered ABSTAIN), weights fixed

| test | real | real_shuffled |
|---|---|---|
| onehop | 33.8 | 42.0 |
| twohop_seen | 100.0 | 100.0 |
| twohop_unseen_entity | 100.0 | 100.0 |
| twohop_unseen_path | 49.0 | 49.0 |
| changed_near | 62.0 | 63.3 |
| changed_mid | 65.3 | 70.7 |
| changed_far | 60.0 | 61.3 |
| abstain_unknown | 100.0 | 100.0 |
| abstain_missing | 100.0 | 100.0 |

#### One-hop accuracy by relation, %: in order -> shuffled

| relation | accuracy |
|---|---|
| lives_in | 49.0 -> 57.6 |
| born_in | 38.2 -> 52.1 |
| works_for | 5.7 -> 5.7 |

#### Retrieval scored apart from the answer (real lookup)

| test | evidence holds the answer record | accuracy when it does | when it does not |
|---|---|---|---|
| onehop | 100.0 | 33.8 | – |
| twohop_seen | 100.0 | 100.0 | – |
| twohop_unseen_entity | 100.0 | 100.0 | – |
| twohop_unseen_path | 49.0 | 100.0 | 0.0 |
| changed_near | 100.0 | 62.0 | – |
| changed_mid | 100.0 | 65.3 | – |
| changed_far | 100.0 | 60.0 | – |
| abstain_unknown | 100.0 | 100.0 | – |
| abstain_missing | 100.0 | 100.0 | – |

