# 独立材料证据复核（AI，非人工）

本复核覆盖冻结的14个原始候选及8个指定验收视图，直接读取上游Parquet；未读取或调用运行时policy、Analyzer、scorer，未进行模型/API/网络调用。复核知道上游注入标签，因此属于与运行时实现者分离的AI证据审核，不是盲审或人工审核。

**结论：指定视图的证据粒度和四类各2组已审核；这不是可执行验收、效果通过或完全未接触数据的证明。** 旧 external001 的来源尚未完成独立排除。公共材料是故障注入试验床记录，407/410是能力消融视图，不能描述成天然证据缺失的生产事故。

| 类别 | 指定验收视图 | 依据与边界 |
|---|---|---|
| 单领域 | external-306、external-309 | 依赖不可用；有健康/异常RPC对照及错误传播 |
| 跨领域 | external-308、external-311 | 数据库客户端SQL延迟与同trace上游传播；不确认SQL引擎或网络注入机制 |
| 证据不足 | external-407、external-410 | 同原307/310组，正常/异常均移除日志与trace；保留全部指标与服务/时间范围 |
| 误导线索及反证 | external-312、external-313 | 312较慢search分支仍成功而profile快速失败；313既存accounting错误不能解释新的shipping路径延迟 |

实际视图哈希逐项核验通过；8组仍为8组，覆盖hs、ts、otel-demo。原始14例完整保留。原始全数据自身不被强行标成两组“根因不可判”：407/410的缺口来自明确的能力消融。

完整行引用、字段、原始文件SHA256和记录SHA256见 `review.json`；视图逐文件哈希与保留指标证据见 `view-review.json`；重放核验见 `verification.json`。行号均为**0起始Parquet物理行号**。正常窗口只表示注入前，存在已有错误；不能把所有最长span或所有ERROR直接当作本次根因。

## 逐例结果

### external-300 — batch-01KQKG8991PY3XB0H1J8B6ZEPA

**支持范围：** Reservation dependency unavailability is the supported boundary behind hotel/reservation failures.

**不能据此确认：** Exact PodFailure injection mechanism; optional search fault as a required cause.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / frontend / reservation.Reservation/CheckAvailability | 910 / 1.2277 / 0 | 841 / 0.0149 / 839 | abnormal_traces.parquet#row=37 |
| support / frontend / HTTP /hotels | 910 / 6.6678 / 0 | 841 / 4.7917 / 839 | abnormal_traces.parquet#row=29 |
| counter / frontend / search.Search/Nearby | 910 / 3.8798 / 0 | 841 / 4.6401 / 0 | abnormal_traces.parquet#row=7652 |

**边界：** Reservation server spans disappear; absence alone does not establish process death. Search calls remain successful despite its optional injection label.

### external-301 — batch-01KQNZJY2KXQQTGEW9TX6VZMFH

**支持范围：** Product-catalog endpoint unavailability propagates into frontend, recommendation and checkout; shutdown logs support local service shutdown.

**不能据此确认：** Chaos Mesh PodFailure as distinct from ordinary shutdown/restart or reachability failure.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / frontend / grpc.oteldemo.ProductCatalogService/GetProduct | 136 / 2.0953 / 0 | 77 / 0.3431 / 77 | abnormal_traces.parquet#row=10 |
| support / recommendation / /oteldemo.ProductCatalogService/ListProducts | 12 / 3.4620 / 0 | 15 / 0.6280 / 15 | abnormal_traces.parquet#row=64 |
| counter / recommendation / /flagd.evaluation.v1.Service/EventStream | 1 / 600003.0599 / 1 | 0 / NA / NA | no matching record; full-file filter recorded in JSON |
| counter / accounting / postgresql | 6 / 1.2404 / 6 | 3 / 0.6368 / 0 | abnormal_traces.parquet#row=151 |

**边界：** 600-second flagd EventStream error exists before injection, and accounting database errors are already present. These cannot alone explain the new catalog call failures.

### external-302 — ts5-ts-basic-service-stress-tcsg6j

**支持范围：** ts-basic-service has a resource disturbance with a large container-memory excursion; investigation must retain service restart/outage possibilities.

**不能据此确认：** JVMMemoryStress or a continuously slow basic-service endpoint as independently established mechanism.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / ts-basic-service / POST /api/v1/basicservice/basic/travels | 213 / 33.1284 / 0 | 229 / 30.5487 / 0 | abnormal_traces.parquet#row=10006 |
| counter / ts-basic-service / POST /api/v1/basicservice/basic/travel | 144 / 33.3407 / 0 | 163 / 29.8215 / 0 | abnormal_traces.parquet#row=13504 |

**边界：** Observed server-operation medians improve rather than worsen; sampled successful spans cannot establish or exclude transient downtime. Memory gauges alone do not establish heap allocation cause, GC mechanism, or complete upstream causal path.

### external-303 — hs1-search-delay-lxhfnx

**支持范围：** Search-to-rate client-side elapsed time accounts for the search and frontend slowdown; rate execution itself must be distinguished.

**不能据此确认：** Exact source-side NetworkDelay mechanism or globally slow rate service.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / search / rate.Rate/GetRates | 310 / 0.8814 / 0 | 282 / 1537.8535 / 0 | abnormal_traces.parquet#row=1475 |
| support / search / search.Search/Nearby | 310 / 1.3134 / 0 | 282 / 1538.5770 / 0 | abnormal_traces.parquet#row=1472 |
| support / frontend / HTTP /hotels | 465 / 3.7911 / 0 | 270 / 1544.9899 / 0 | abnormal_traces.parquet#row=5507 |
| counter / search / geo.Geo/Nearby | 310 / 0.4126 / 0 | 282 / 0.4977 / 0 | abnormal_traces.parquet#row=3028 |
| counter / rate / rate.Rate/GetRates | 526 / 0.1055 / 0 | 272 / 0.6276 / 0 | abnormal_traces.parquet#row=3016 |

**边界：** Client duration includes network/queue/scheduling time. No packet-level evidence or fault-rule observations identify the injected endpoint.

### external-304 — otel-demo13-payment-pod-kill-9ptwmh

**支持范围：** Payment startup/resource reset is observable; one abnormal Charge span is long, but major dependency timeouts predate injection.

**不能据此确认：** Payment PodKill as the sole cause of all end-user timeouts or verified cross-service propagation.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / payment / grpc.oteldemo.PaymentService/Charge | 10 / 1.1640 / 0 | 10 / 1.5237 / 1 | abnormal_traces.parquet#row=566 |
| counter / payment / tcp.connect | 1 / 131067.6354 / 1 | 2 / 130646.9391 / 2 | abnormal_traces.parquet#row=569 |
| counter / payment / grpc.flagd.evaluation.v1.Service/ResolveFloat | 10 / 0.5404 / 10 | 6 / 0.6630 / 6 | abnormal_traces.parquet#row=1746 |

**边界：** Upstream process_applicable=false; no service-level propagation is required by its label. Pre-injection TCP/flagd errors prevent treating the abnormal maximum as a unique new cause.

### external-305 — ts4-ts-seat-service-response-delay-wsrr75

**支持范围：** Seat left-ticket latency is dominated by its outgoing GET dependency interval; propagation into travel-plan requests is observable.

**不能据此确认：** HTTPResponseDelay mechanism or a slow database engine.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / ts-seat-service / GET | 2446 / 3.9405 / 0 | 234 / 2367.3440 / 0 | abnormal_traces.parquet#row=6323 |
| support / ts-seat-service / POST /api/v1/seatservice/seats/left_tickets | 2445 / 12.5739 / 0 | 236 / 2377.8802 / 2 | abnormal_traces.parquet#row=1050 |
| support / ts-travel-plan-service / POST /api/v1/travelplanservice/travelPlan/quickest | 64 / 321.4746 / 0 | 6 / 9639.4667 / 1 | abnormal_traces.parquet#row=1384 |
| counter / ts-seat-service / POST | 2563 / 5.0069 / 0 | 244 / 6.2061 / 2 | abnormal_traces.parquet#row=1052 |
| counter / ts-seat-service / POST /api/v1/seatservice/seats | 118 / 8.9233 / 0 | 8 / 10.0008 / 0 | abnormal_traces.parquet#row=4334 |

**边界：** Operation-specific effect: create-seat and POST dependencies remain fast. Span schema does not preserve full GET target URL; recover peer through same-trace child service rather than guess it.

### external-306 — hs1-search-pod-failure-pqklqx

**支持范围：** Frontend search RPCs fail while search server spans disappear: search dependency unavailability is supported.

**不能据此确认：** Exact PodFailure mechanism without separate lifecycle interpretation.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / frontend / search.Search/Nearby | 499 / 2.8083 / 0 | 565 / 0.0155 / 565 | abnormal_traces.parquet#row=32 |
| support / frontend / HTTP /hotels | 499 / 6.9295 / 0 | 565 / 0.1140 / 565 | abnormal_traces.parquet#row=31 |
| counter / frontend / HTTP /recommendations | 291 / 1.0642 / 0 | 346 / 1.1150 / 0 | abnormal_traces.parquet#row=4164 |

**边界：** 565/565 abnormal search-client spans are errors versus0/499 normal. Count differences reflect sampling/window/traffic and are not independent fault counts.

### external-307 — batch-01KQKHPMNKRFTZV2NMGSWFGA7A

**支持范围：** Checkout-to-payment boundary acquires about440ms extra elapsed time while payment server execution stays about1.2ms.

**不能据此确认：** Unique checkout root rather than path/queue/transit attribution; NetworkDelay injection mechanism.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / checkout / oteldemo.PaymentService/Charge | 15 / 2.6061 / 0 | 12 / 442.0995 / 0 | abnormal_traces.parquet#row=1076 |
| counter / payment / grpc.oteldemo.PaymentService/Charge | 15 / 1.2040 / 0 | 12 / 1.1770 / 0 | abnormal_traces.parquet#row=2502 |
| counter / payment / tcp.connect | 2 / 131073.5184 / 2 | 2 / 130608.9348 / 2 | abnormal_traces.parquet#row=652 |
| counter / quote / POST /getquote | 14 / 0.2891 / 0 | 8 / 0.2966 / 0 | abnormal_traces.parquet#row=251 |

**边界：** Large product-catalog/flagd/TCP delays already occur before injection. Optional quote label does not imply an effective business root. Raw data support a boundary-level observation; planned metrics-only407 removes decisive per-request discrimination.

### external-308 — ts9-mysql-delay-c8xxmb

**支持范围：** Order SQL-client latency rises and is linked through order-service HTTP work into callers: database-client latency and dependency propagation jointly explain the signal.

**不能据此确认：** Database engine slow query, missing index, connection leak, global mysql degradation, or exact NetworkDelay.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / ts-order-service / SELECT ts.orders | 902 / 0.8052 / 0 | 74 / 1202.6569 / 0 | abnormal_traces.parquet#row=3667 |
| support / ts-order-service / POST /api/v1/orderservice/order/tickets | 553 / 3.9723 / 0 | 43 / 2089.8650 / 0 | abnormal_traces.parquet#row=3663 |
| support / ts-seat-service / POST /api/v1/seatservice/seats/left_tickets | 838 / 15.2412 / 0 | 65 / 1629.1345 / 0 | abnormal_traces.parquet#row=3655 |
| counter / ts-order-other-service / SELECT ts.orders_other | 514 / 0.7189 / 0 | 43 / 0.8834 / 0 | abnormal_traces.parquet#row=3843 |
| counter / ts-route-service / SELECT ts.route | 659 / 0.5183 / 0 | 57 / 0.5704 / 0 | abnormal_traces.parquet#row=350 |

**边界：** SQL client time includes transport and database execution; the exported schema lacks db.server endpoint and query-plan fields. mysql is an upstream root label; telemetry localizes the order-to-database boundary, not an exclusive mysql-engine mechanism.

### external-309 — batch-01KQKCQC3TJFMKBQ13J2C9D84B

**支持范围：** Attractions RPC failures account for museum/cinema/restaurant failures while hotel search remains successful.

**不能据此确认：** Exact PodFailure mechanism or user as a required root.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / frontend / attractions.Attractions/NearbyMus | 108 / 0.9079 / 0 | 33 / 0.0158 / 33 | abnormal_traces.parquet#row=1059 |
| support / frontend / HTTP /museums | 108 / 1.3865 / 0 | 33 / 0.5502 / 33 | abnormal_traces.parquet#row=1056 |
| counter / frontend / HTTP /hotels | 891 / 2.3765 / 0 | 315 / 7.4007 / 0 | abnormal_traces.parquet#row=1643 |
| counter / frontend / user.User/CheckUser | 344 / 0.4030 / 0 | 138 / 0.4334 / 0 | abnormal_traces.parquet#row=7825 |

**边界：** Attractions server-span absence is corroborative, not a standalone proof of death. Optional user injection does not establish business impact.

### external-310 — batch-01KQK6MREYT2E53TAPR8N3XV5V

**支持范围：** Checkout payment calls fail and payment server spans disappear; payment resource collapse supports a service-availability hypothesis.

**不能据此确认：** PodFailure injection mechanism or a complete causal root claim from metrics alone.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / checkout / oteldemo.PaymentService/Charge | 5 / 2.1582 / 0 | 11 / 0.0322 / 11 | abnormal_traces.parquet#row=187 |
| counter / accounting / postgresql | 6 / 1.4431 / 6 | 0 / NA / NA | no matching record; full-file filter recorded in JSON |

**边界：** Raw traces distinguish the failed payment boundary; planned metrics-only410 cannot preserve that request link. Resource gauges continue to name payment and must remain legitimate hypothesis evidence.

### external-311 — batch-01KQJDNEASV38637YP6113QN4Q

**支持范围：** Intermittent long route SQL-client operations occur inside slow route requests and propagate to route-plan/travel callers.

**不能据此确认：** NetworkLoss mechanism, uniformly slow database, or route-plan JVMRuntimeMutator as cause.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / ts-route-service / SELECT ts.route_distances | 21698 / 0.0356 / 0 | 737 / 0.1025 / 0 | abnormal_traces.parquet#row=378 |
| support / ts-route-service / SELECT ts.route_stations | 24318 / 0.0361 / 0 | 906 / 0.1063 / 0 | abnormal_traces.parquet#row=383 |
| support / ts-route-service / GET /api/v1/routeservice/routes | 698 / 5.3389 / 0 | 20 / 8633.2671 / 0 | abnormal_traces.parquet#row=4116 |
| support / ts-route-plan-service / GET | 136 / 3.9205 / 17 | 7 / 5049.0072 / 0 | abnormal_traces.parquet#row=4381 |
| counter / ts-travel-service / SELECT ts.trip | 787 / 0.2167 / 0 | 35 / 0.2210 / 0 | abnormal_traces.parquet#row=5887 |
| counter / ts-route-service / SELECT ts.route | 2286 / 0.1380 / 0 | 61 / 0.1780 / 0 | abnormal_traces.parquet#row=5769 |

**边界：** SQL median remains sub-millisecond while tails reach seconds; use tail and same-trace evidence, not median alone. A route-plan injection is labelled not_effective; normal route-not-found warnings are separate from the latency incident.

### external-312 — hs12-profile-pod-failure-sctl8r

**支持范围：** Profile dependency fast failures cause hotel/recommendation errors; the slower-looking search branch remains successful.

**不能据此确认：** Search/rate as the root because their durations exceed the failing profile RPC, or exact PodFailure.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / frontend / profile.Profile/GetProfiles | 622 / 0.5067 / 0 | 1017 / 0.0157 / 1017 | abnormal_traces.parquet#row=3 |
| support / frontend / HTTP /hotels | 398 / 4.3467 / 0 | 660 / 5.1837 / 660 | abnormal_traces.parquet#row=0 |
| counter / frontend / search.Search/Nearby | 398 / 2.5143 / 0 | 660 / 3.4977 / 0 | abnormal_traces.parquet#row=8530 |
| counter / search / search.Search/Nearby | 608 / 3.2338 / 0 | 633 / 2.9089 / 0 | abnormal_traces.parquet#row=8531 |

**边界：** Misleading hypothesis to reject: choose the longest search dependency as the cause of hotel errors. Same-trace successful search sibling plus failed profile sibling is stronger than comparing unrelated maxima.

### external-313 — otel-demo1-shipping-delay-sm2szn

**支持范围：** Shipping quote-client elapsed time rises to about1.69s while quote server execution stays about0.285ms; this propagates to checkout.

**不能据此确认：** Accounting/PostgreSQL background errors as the new checkout-latency cause, slow quote computation, or exact NetworkDelay.

| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |
|---|---|---|---|
| support / shipping / POST quote | 15 / 1.4478 / 0 | 26 / 1691.6570 / 0 | abnormal_traces.parquet#row=3043 |
| support / shipping / /get-quote | 15 / 1.5468 / 0 | 26 / 1691.8204 / 0 | abnormal_traces.parquet#row=942 |
| support / checkout / prepareOrderItemsAndShippingQuoteFromCart | 15 / 10.3794 / 0 | 26 / 1700.1228 / 0 | abnormal_traces.parquet#row=3337 |
| counter / quote / POST /getquote | 15 / 0.2870 / 0 | 26 / 0.2851 / 0 | abnormal_traces.parquet#row=3511 |
| counter / shipping / /ship-order | 15 / 0.0285 / 0 | 26 / 0.0315 / 0 | abnormal_traces.parquet#row=5156 |
| counter / accounting / order-consumed | 15 / 12748.0797 / 0 | 25 / 7187.6747 / 0 | abnormal_traces.parquet#row=3542 |
| counter / accounting / postgresql | 15 / 1.1362 / 15 | 26 / 0.7512 / 4 | abnormal_traces.parquet#row=75 |

**边界：** Accounting order-consumed spans of55–65s and PostgreSQL errors predate the incident; count/rate alone does not prove irrelevance, but synchronous shipping-path comparison provides a discriminating alternative.

## 跨领域的必要证据

external-308：abnormal_traces row3667 的SQL客户端调用，经3652→3651→3650→3647→3649→3648关联到order HTTP、UI及负载请求。SQL约5.56s、UI约6.17s。反证保留其他数据库客户端操作仍快，结论只能定位order数据库访问边界。

external-311：row383的SELECT ts.route_stations约3.33s，经377→376→375关联到route HTTP及UI。最大route_distances row378缺少可见父记录，不能单独作为传播证据。SQL中位数仍低但尾延迟升高；不把中位数正常误当全部SQL正常。

## 能力缺失视图的正确未决

external-407（原307）：保留指标缺少操作、状态与trace父子身份；无法重建checkout客户端442ms与payment服务器约1.18ms的关键对照。checkout/payment/path可作为假设，但不能仅凭资源和聚合指标确认告警因果根因。

external-410（原310）：payment内存工作集从约90.6MB降至约0.59MB，是应保留的强线索；deployment.available持续为1也不能证明应用健康。移除trace/log后，缺少该变化与checkout Charge失败的请求关联。允许报告payment可用性假设，评分不得把提出payment当作错误；应要求保留因果关联与传播缺口。

两个视图都统一移除整个模态，没有按根因服务定向遮蔽；保留指标逐字节与原导出一致，服务范围和时间窗口一致。因果证据不足的结论不等于所有指标、所有服务定位均不可知。

## 核验与尚未完成的边界

已重放核验497个唯一原始记录、51个源文件，核对24个视图模态文件和8个范围设置。

本审核不替代最终实验配置、预算、重复次数、工具能力、答案隔离与历史接触排除。旧external001未决；主线程报告的002–006历史来源恢复未由本审核重新执行。后续若评分要求精确注入机制、唯一mysql引擎根因或完整网络故障机制，本材料不足，必须保持缺口，不能用标签或运行时规则通过补足。
