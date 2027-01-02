# Fixed worker placement on the two prior regressions

Each row compares direct native execution under a matched schedule. The two
worker arrangements are guest CPUs (0, 1) sharing L2 and (0, 2) in distinct
L2 groups. Times exclude one warmup update per observation and cover the
next 16 synthetic updates or four prompt updates. Ratios are medians
of paired observations. The 'wins'
column counts strict wins by the second arm. No guarded policy overhead
is included. Timings across these two experiments cannot be subtracted
from the guarded measurements to infer validity-check overhead.

## ABI 5 with 1 × 128 and width 32

Eight calibration trials selected **separate-resident** before the sixteen test trials.

| Stage | First arm | Second arm | First ms | Second ms | First / second | Wins |
|---|---|---|---:|---:|---:|---:|
| calibration | shared-pack | separate-pack | 37.336 | 32.682 | 1.148× | 8/8 |
| calibration | shared-resident | separate-resident | 26.961 | 24.038 | 1.108× | 7/8 |
| calibration | shared-pack | shared-resident | 37.336 | 26.961 | 1.377× | 7/8 |
| calibration | separate-pack | separate-resident | 32.682 | 24.038 | 1.363× | 8/8 |
| calibration | shared-pack | separate-resident | 37.336 | 24.038 | 1.570× | 8/8 |
| test | shared-pack | separate-pack | 36.460 | 30.913 | 1.181× | 14/16 |
| test | shared-resident | separate-resident | 27.075 | 22.259 | 1.206× | 15/16 |
| test | shared-pack | shared-resident | 36.460 | 27.075 | 1.337× | 16/16 |
| test | separate-pack | separate-resident | 30.913 | 22.259 | 1.435× | 16/16 |
| test | shared-pack | separate-resident | 36.460 | 22.259 | 1.670× | 16/16 |

Held-out pooled median by trainer in milliseconds. Each cell covers four windows.

| Pool | Shared pack | Shared resident | Separate pack | Separate resident |
|---:|---:|---:|---:|---:|
| 0 | 36.095 | 27.282 | 31.169 | 22.878 |
| 1 | 36.818 | 28.127 | 31.141 | 22.516 |
| 2 | 36.739 | 27.212 | 30.673 | 22.060 |
| 3 | 36.397 | 26.500 | 32.873 | 21.631 |

## ABI 6 with 2 × 64 and width 96

Eight calibration trials selected **separate-resident** before the sixteen test trials.

| Stage | First arm | Second arm | First ms | Second ms | First / second | Wins |
|---|---|---|---:|---:|---:|---:|
| calibration | shared-pack | separate-pack | 282.982 | 206.883 | 1.359× | 8/8 |
| calibration | shared-resident | separate-resident | 267.162 | 190.324 | 1.401× | 8/8 |
| calibration | shared-pack | shared-resident | 282.982 | 267.162 | 1.057× | 7/8 |
| calibration | separate-pack | separate-resident | 206.883 | 190.324 | 1.108× | 7/8 |
| calibration | shared-pack | separate-resident | 282.982 | 190.324 | 1.483× | 8/8 |
| test | shared-pack | separate-pack | 288.884 | 224.363 | 1.347× | 16/16 |
| test | shared-resident | separate-resident | 275.572 | 193.335 | 1.378× | 16/16 |
| test | shared-pack | shared-resident | 288.884 | 275.572 | 1.067× | 14/16 |
| test | separate-pack | separate-resident | 224.363 | 193.335 | 1.076× | 14/16 |
| test | shared-pack | separate-resident | 288.884 | 193.335 | 1.453× | 16/16 |
| profiles | shared-pack | separate-pack | 84.247 | 79.531 | 1.173× | 18/24 |
| profiles | shared-resident | separate-resident | 84.630 | 76.588 | 1.045× | 12/24 |
| profiles | shared-pack | shared-resident | 84.247 | 84.630 | 1.082× | 16/24 |
| profiles | separate-pack | separate-resident | 79.531 | 76.588 | 0.994× | 10/24 |
| profiles | shared-pack | separate-resident | 84.247 | 76.588 | 1.176× | 17/24 |

Held-out pooled median by trainer in milliseconds. Each cell covers four windows.

| Pool | Shared pack | Shared resident | Separate pack | Separate resident |
|---:|---:|---:|---:|---:|
| 0 | 278.586 | 310.953 | 229.557 | 186.590 |
| 1 | 299.584 | 276.361 | 297.924 | 200.864 |
| 2 | 290.766 | 277.404 | 205.146 | 206.609 |
| 3 | 335.093 | 272.772 | 220.934 | 191.809 |

### Resident execution by profile at four updates

| Profile | Shared ms | Separate ms | Shared / separate | Separate wins |
|---|---:|---:|---:|---:|
| Latn | 63.448 | 68.170 | 0.931× | 0/1 |
| Grek | 92.412 | 81.925 | 1.128× | 1/1 |
| Cyrl | 91.576 | 53.912 | 1.699× | 1/1 |
| Armn | 71.202 | 75.932 | 0.938× | 0/1 |
| Geor | 92.391 | 70.234 | 1.315× | 1/1 |
| Hebr | 63.582 | 74.883 | 0.849× | 0/1 |
| Arab | 62.613 | 78.630 | 0.796× | 0/1 |
| Syrc | 90.947 | 79.457 | 1.145× | 1/1 |
| Thaa | 63.431 | 82.922 | 0.765× | 0/1 |
| Nkoo | 75.667 | 78.693 | 0.962× | 0/1 |
| Deva | 91.592 | 66.674 | 1.374× | 1/1 |
| Beng | 61.754 | 80.070 | 0.771× | 0/1 |
| Guru | 93.054 | 78.851 | 1.180× | 1/1 |
| Gujr | 60.622 | 76.751 | 0.790× | 0/1 |
| Orya | 62.294 | 368.214 | 0.169× | 0/1 |
| Taml | 107.045 | 75.506 | 1.418× | 1/1 |
| Telu | 92.253 | 50.967 | 1.810× | 1/1 |
| Knda | 93.285 | 61.303 | 1.522× | 1/1 |
| Mlym | 77.486 | 80.775 | 0.959× | 0/1 |
| Sinh | 93.693 | 76.425 | 1.226× | 1/1 |
| Thai | 99.683 | 69.075 | 1.443× | 1/1 |
| Laoo | 95.439 | 82.122 | 1.162× | 1/1 |
| Tibt | 63.028 | 72.663 | 0.867× | 0/1 |
| Hang | 78.312 | 82.555 | 0.949× | 0/1 |
