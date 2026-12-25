
### R1

| arm | lr | seeds | non-emb | final loss | kv1_T256 | kv2_T256 | kv4_T256 | mqar16_T256 | value_swap_T256 | query_change_T256 | ordered_T256 | passkey_T256 | kv1_T1024 | ordered_T1024 | passkey_T1024 | tok/s |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A6 | 0.0005 | 101,202,303 | 4,418,020 | 1.063 ± 0.074 | 100.0 | 75.3 ± 0.7 | 52.4 ± 0.5 | 19.5 ± 0.2 | 36.8 ± 0.9 | 24.7 ± 1.4 | 100.0 | 99.9 ± 0.1 | 100.0 | 6.3 ± 0.0 | 86.1 ± 6.3 | 11702 ± 1186 |

### L1 (test BPB at the end; dev BPB chose the rate)

| arm | lr | seeds | non-emb | dev BPB | test BPB | test BCIR docs | test GPT Data | tok/s | 4K state MiB |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
