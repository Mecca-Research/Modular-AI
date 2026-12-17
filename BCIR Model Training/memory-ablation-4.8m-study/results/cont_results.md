Seeds per arm: plain [101], memory [101]


#### Answer accuracy, % (abstention items: share answered ABSTAIN)

| test | plain | memory |
|---|---|---|
| onehop | – | – |
| twohop_seen | – | – |
| twohop_unseen_entity | – | – |
| twohop_unseen_path | – | – |
| changed_near | – | – |
| changed_mid | – | – |
| changed_far | – | – |
| abstain_unknown | – | – |
| abstain_missing | – | – |

#### Abstained, % of items

| test | plain | memory |
|---|---|---|
| onehop | – | – |
| twohop_seen | – | – |
| twohop_unseen_entity | – | – |
| twohop_unseen_path | – | – |
| changed_near | – | – |
| changed_mid | – | – |
| changed_far | – | – |
| abstain_unknown | – | – |
| abstain_missing | – | – |

#### Stale answer after a fact change, % (weights fixed)

| test | plain | memory |
|---|---|---|
| changed_near | – | – |
| changed_mid | – | – |
| changed_far | – | – |

#### Structured readouts: entity link / relation path correct, %

| test | plain | memory |
|---|---|---|
| onehop link | – | – |
| twohop_unseen_entity link | – | – |
| twohop_unseen_path link | – | – |
| onehop path | – | – |
| twohop_unseen_entity path | – | – |
| twohop_unseen_path path | – | – |

#### Long-context continuity, token accuracy % (no evidence for any arm)

| test | plain | memory |
|---|---|---|
| passkey_T1024 | 9.4 | 9.4 |
| passkey_T2048 | 8.2 | 8.2 |
| passkey_T4096 | 10.3 | 10.3 |
| kv4_T512 | 0.8 | 1.2 |
| kv8_T1024 | 1.0 | 1.1 |
| value_swap_T1024 | 0.9 | 1.0 |

#### Long-context continuity, exact %

| test | plain | memory |
|---|---|---|
| passkey_T1024 | 0.0 | 0.0 |
| passkey_T2048 | 0.0 | 0.0 |
| passkey_T4096 | 0.0 | 0.0 |
| kv4_T512 | 0.0 | 0.0 |
| kv8_T1024 | 0.0 | 0.0 |
| value_swap_T1024 | 0.0 | 0.0 |

#### Cost

| test | plain | memory |
|---|---|---|
| params | 4,738,680 | 4,937,950 |
| train tokens | 9,830,400 | 9,830,400 |
| train tok/s | 5,582 | 5,009 |
| train CPU s | 3,595 | 4,030 |
| train peak RSS MB | 2,781 | 3,116 |
| eval CPU ms / question (one-hop) | – | – |
| eval CPU ms / question (changed_far) | – | – |
| retrieval CPU ms / question | – | – |
| eval CPU ms / seq (passkey_T4096) | 768 | 919 |
| eval peak RSS MB | 800 | 823 |

Store build cost (CPU, size): struct DB 0.59 ms, 104,527 bytes; BM25 text store 17.16 ms, 312,259 bytes.
