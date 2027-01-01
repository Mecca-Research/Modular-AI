#### Answer accuracy, %: records in join order -> shuffled at test time

| test | original (3 seeds) | shuffled_records (1 seed) | shuffled_records+hop_readout (3 seeds) |
|---|---|---|---|
| onehop | 65.8 ± 20.9 -> 28.0 ± 9.5 | 64.8 -> 73.0 | 56.6 ± 3.5 -> 63.2 ± 4.3 |
| twohop_seen | 95.0 ± 8.7 -> 80.8 ± 20.3 | 100.0 -> 100.0 | 100.0 ± 0.0 -> 100.0 ± 0.0 |
| twohop_unseen_entity | 96.8 ± 5.6 -> 83.3 ± 17.4 | 100.0 -> 100.0 | 100.0 ± 0.0 -> 100.0 ± 0.0 |
| twohop_unseen_path | 2.0 ± 2.0 -> 2.0 ± 2.0 | 0.0 -> 0.0 | 82.5 ± 29.0 -> 82.5 ± 29.0 |
| changed_near | 71.1 ± 13.2 -> 54.0 ± 10.0 | 78.7 -> 81.3 | 71.8 ± 4.4 -> 75.3 ± 4.2 |
| changed_mid | 76.2 ± 12.3 -> 57.3 ± 11.2 | 80.0 -> 82.0 | 73.1 ± 4.1 -> 75.6 ± 5.6 |
| changed_far | 72.2 ± 15.5 -> 51.8 ± 13.5 | 76.0 -> 79.3 | 69.3 ± 4.7 -> 72.4 ± 4.3 |
| abstain_unknown | 100.0 ± 0.0 -> 100.0 ± 0.0 | 100.0 -> 100.0 | 100.0 ± 0.0 -> 100.0 ± 0.0 |
| abstain_missing | 100.0 ± 0.0 -> 100.0 ± 0.0 | 100.0 -> 100.0 | 100.0 ± 0.0 -> 100.0 ± 0.0 |

#### One-hop accuracy by relation, %: in order -> shuffled

| relation | original | shuffled_records | shuffled_records+hop_readout |
|---|---|---|---|
| lives_in | 84.5 ± 23.3 -> 36.4 ± 9.8 | 58.9 -> 69.5 | 58.9 ± 5.4 -> 66.0 ± 7.6 |
| born_in | 84.3 ± 24.9 -> 33.3 ± 10.5 | 46.5 -> 58.3 | 39.4 ± 11.4 -> 50.0 ± 7.3 |
| works_for | 13.7 ± 19.6 -> 8.6 ± 12.5 | 98.1 -> 98.1 | 76.8 ± 17.2 -> 77.1 ± 16.5 |

#### Relation path readout correct, % (records in order)

| test | original | shuffled_records | shuffled_records+hop_readout |
|---|---|---|---|
| onehop | 100.0 ± 0.0 | 100.0 | 100.0 ± 0.0 |
| twohop_seen | 99.8 ± 0.3 | 100.0 | 100.0 ± 0.0 |
| twohop_unseen_entity | 100.0 ± 0.0 | 100.0 | 100.0 ± 0.0 |
| twohop_unseen_path | 0.5 ± 0.9 | 0.0 | 83.0 ± 29.4 |
| changed_near | 100.0 ± 0.0 | 100.0 | 100.0 ± 0.0 |
| changed_mid | 100.0 ± 0.0 | 100.0 | 100.0 ± 0.0 |
| changed_far | 100.0 ± 0.0 | 100.0 | 100.0 ± 0.0 |
