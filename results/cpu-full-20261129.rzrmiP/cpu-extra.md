# CPU 補充實驗

| 階段 | 測資 | 方法 | Threads | Chunks/thread | N | Wall s 中位數 | 峰值 RSS GiB 中位數 |
|---|---|---|---:|---:|---:|---:|---:|
| strong | linux | dc | 1 | — | 1 | 282.820 | 7.284 |
| strong | linux | dc | 2 | — | 1 | 174.110 | 6.854 |
| strong | linux | dc | 4 | — | 1 | 126.154 | 6.976 |
| strong | linux | dc | 8 | — | 1 | 82.643 | 7.514 |
| strong | llvm | rs | 1 | — | 1 | 106.356 | 5.193 |
| strong | llvm | rs | 2 | — | 1 | 69.644 | 5.348 |
| strong | llvm | rs | 4 | — | 1 | 51.844 | 5.327 |
| strong | llvm | rs | 8 | — | 1 | 33.538 | 5.552 |
| strong | linux | git-dc | 1 | — | 1 | 295.962 | 1.062 |
| strong | linux | git-dc | 2 | — | 1 | 216.383 | 1.181 |
| strong | linux | git-dc | 4 | — | 1 | 181.275 | 1.145 |
| strong | linux | git-dc | 8 | — | 1 | 144.841 | 1.256 |
| weak | w1 | dc | 1 | — | 3 | 1.841 | 0.278 |
| weak | w1 | rs | 1 | — | 3 | 1.207 | 0.278 |
| weak | w2 | dc | 2 | — | 3 | 2.320 | 0.566 |
| weak | w2 | rs | 2 | — | 3 | 1.755 | 0.565 |
| weak | w4 | dc | 4 | — | 3 | 2.595 | 1.129 |
| weak | w4 | rs | 4 | — | 3 | 1.915 | 1.129 |
| weak | w8 | dc | 8 | — | 3 | 12.448 | 2.268 |
| weak | w8 | rs | 8 | — | 3 | 5.774 | 2.273 |
| hash-baseline | git | git-dc | 1 | — | 1 | 14.632 | 0.062 |
| hash-baseline | git | git-ossl | 1 | — | 1 | 5.604 | 0.064 |
| chunks | linux | dc | 8 | 1 | 1 | 95.155 | 7.179 |
| chunks | linux | dc | 8 | 4 | 1 | 84.751 | 7.320 |
| chunks | linux | dc | 8 | 16 | 1 | 83.382 | 7.110 |
| chunks | linux | dc | 8 | 64 | 1 | 83.300 | 7.200 |
| schedule | w8 | dc | 8 | — | 1 | 12.192 | 2.271 |
| schedule | linux | dc | 8 | — | 1 | 84.037 | 7.299 |
| schedule | w8 | plain | 8 | — | 1 | 8.562 | 2.252 |
| schedule | linux | plain | 8 | — | 1 | 54.352 | 7.180 |
| schedule | w8 | level | 8 | — | 1 | 14.424 | 4.854 |
| schedule | w8 | plain-level | 8 | — | 1 | 8.754 | 5.027 |
| sensitivity | d10 | git-dc | 8 | — | 1 | 5.027 | 0.097 |
| sensitivity | d10 | rs | 8 | — | 1 | 1.160 | 0.238 |
| sensitivity | d50 | git-dc | 8 | — | 1 | 5.062 | 0.190 |
| sensitivity | d50 | rs | 8 | — | 1 | 1.220 | 0.288 |
| sensitivity | d250 | git-dc | 8 | — | 1 | 5.124 | 0.254 |
| sensitivity | d250 | rs | 8 | — | 1 | 1.234 | 0.385 |
| sensitivity | big | git-dc | 8 | — | 1 | 10.403 | 0.382 |
| sensitivity | big | dc | 8 | — | 1 | 7.618 | 0.811 |
| sensitivity | big | rs | 8 | — | 1 | 3.668 | 0.776 |
| sensitivity | ref | git-dc | 8 | — | 1 | 6.500 | 0.104 |
| sensitivity | ref | dc | 8 | — | 1 | 4.197 | 0.448 |

## Strong scaling

| 測資 | 方法 | Threads | 加速比 | 平行效率 |
|---|---|---:|---:|---:|
| linux | dc | 1 | 1.00× | 100.0% |
| linux | dc | 2 | 1.62× | 81.2% |
| linux | dc | 4 | 2.24× | 56.0% |
| linux | dc | 8 | 3.42× | 42.8% |
| llvm | rs | 1 | 1.00× | 100.0% |
| llvm | rs | 2 | 1.53× | 76.4% |
| llvm | rs | 4 | 2.05× | 51.3% |
| llvm | rs | 8 | 3.17× | 39.6% |
| linux | git-dc | 1 | 1.00× | 100.0% |
| linux | git-dc | 2 | 1.37× | 68.4% |
| linux | git-dc | 4 | 1.63× | 40.8% |
| linux | git-dc | 8 | 2.04× | 25.5% |

## Weak scaling

| 測資 | 方法 | Threads | Pass 1 walk s | Delta 還原 GB/s/thread |
|---|---|---:|---:|---:|
| w1 | dc | 1 | 1.795 | 0.032 |
| w1 | rs | 1 | 1.169 | — |
| w2 | dc | 2 | 2.252 | 0.016 |
| w2 | rs | 2 | 1.687 | 0.016 |
| w4 | dc | 4 | 2.461 | 0.004 |
| w4 | rs | 4 | 1.777 | 0.004 |
| w8 | dc | 8 | 3.097 | 0.269 |
| w8 | rs | 8 | 2.078 | 0.723 |

## 未通過或未執行

- `correctness-linux-level-memory`: Full level-sync on a large pack may exceed 16 GiB; w8 provides a bounded Linux slice.
- `correctness-llvm-level-memory`: Full level-sync on a large pack may exceed 16 GiB; w8 provides a bounded Linux slice.
- `correctness-w16-level-memory`: Full level-sync on a large pack may exceed 16 GiB; w8 provides a bounded Linux slice.
- `schedule-linux-level-memory`: Full level-sync on a large pack may exceed 16 GiB; w8 provides a bounded Linux slice.
- `schedule-linux-plain-level-memory`: Full level-sync on a large pack may exceed 16 GiB; w8 provides a bounded Linux slice.
