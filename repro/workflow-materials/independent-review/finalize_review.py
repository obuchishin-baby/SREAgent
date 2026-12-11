from pathlib import Path
import json,hashlib,collections
import pyarrow as pa,pyarrow.parquet as pq
B=Path.cwd();O=B/'repro/workflow-materials/independent-review';D=B/'artifacts/workflow-evaluation/preparation/independent-review';V=B/'artifacts/workflow-evaluation/review-views-v1/observations';SRC=B/'artifacts/workflow-evaluation/preparation/bundle-v2/observations'
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
 return h.hexdigest()
def rows(f):
 t=pq.read_table(f)
 for i,x in enumerate(t.schema):
  if pa.types.is_timestamp(x.type):t=t.set_column(i,x.name,t.column(i).cast(pa.string()))
 return t.to_pylist()
def ref(f,i,r):
 v={k:x for k,x in r.items() if x is not None};return {'file':f.relative_to(B).as_posix(),'file_sha256':sha(f),'row_index_zero_based':i,'record_sha256':hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest(),'fields':v}
plan=json.loads((B/'repro/workflow-materials/view-plan-v1.json').read_text());auditpath=B/'artifacts/workflow-evaluation/review-views-v1/answers/view-audit.json';audit=json.loads(auditpath.read_text());vm=json.loads((V/'manifest.json').read_text());sm=json.loads((SRC/'manifest.json').read_text());report={'reviewer':'independent_AI_not_human','scope':'Frozen eight acceptance views; evidence/category review only, not executable acceptance approval','plan_sha256':sha(B/'repro/workflow-materials/view-plan-v1.json'),'view_audit_sha256':sha(auditpath),'manifest_sha256':sha(V/'manifest.json'),'checks':[],'views':[],'historical_independence':'Not independently established by this reviewer. Parent reports external002-006 source matches; old external001 remains unresolved. Do not call fully unseen holdout.'}
for view in plan['views']:
 vid=view['case_id'];oid=view['source_case_id'];a=next(x for x in vm['cases'] if x['case_id']==vid);b=next(x for x in sm['cases'] if x['case_id']==oid)
 checks={'case_id':vid,'source_case_id':oid,'scope_equal':a['allowed_services']==b['allowed_services'] and a['window']==b['window'],'files':[],'capabilities':a['modalities']}
 for mod in ['metrics','logs','traces']:
  vf=V/vid/(mod+'.jsonl');sf=SRC/oid/(mod+'.jsonl');vh=sha(vf);sh=sha(sf);removed=mod in view['remove_modalities'];ok=(vf.stat().st_size==0 and a['modalities'][mod]=='unavailable') if removed else(vh==sh and a['modalities'][mod]=='available')
  checks['files'].append({'modality':mod,'view_file':vf.relative_to(B).as_posix(),'view_sha256':vh,'source_sha256':sh,'matches_declared_hash':vh==audit['files'][vid+'/'+mod+'.jsonl'],'matches_plan_source_hash':sh==plan['source_files'][oid+'/'+mod+'.jsonl'],'removed_uniformly':removed,'invariant_pass':ok})
 assert checks['scope_equal'] and all(c['invariant_pass'] and c['matches_declared_hash'] and c['matches_plan_source_hash'] for c in checks['files'])
 report['checks'].append(checks)
 if vid not in ['external-407','external-410']:continue
 d=json.loads((D/(oid+'-raw-summary.json')).read_text());p=B/'artifacts/workflow-evaluation/preparation/raw/cases'/d['source'];item={'case_id':vid,'original_case_id':oid,'group_id':view['group_id'],'category':'insufficient','assessment':'Evidence insufficient to confirm an alarm-causal root and propagation; resource/service hypotheses remain allowed. This is a capability-ablation view of one real recorded injection, not a naturally incomplete incident or a new independent group.','retained_metric_witnesses':[],'schema_inspection':[]}
 for w in ['normal','abnormal']:
  for suf in ['metrics','metrics_histogram','metrics_sum']:
   f=p/(w+'_'+suf+'.parquet');rr=rows(f);schema=pq.read_schema(f);item['schema_inspection'].append({'file':f.relative_to(B).as_posix(),'file_sha256':sha(f),'row_count':len(rr),'columns':schema.names,'trace_id_present':'trace_id' in schema.names,'operation_present':'span_name' in schema.names,'status_present':'attr.status_code' in schema.names})
   if suf=='metrics':
    for svc in (['checkout','payment','quote'] if vid=='external-407' else ['payment','currency','checkout']):
     for m in ['container.memory.working_set','k8s.deployment.available']:
      z=[(i,r) for i,r in enumerate(rr) if r['service_name']==svc and r['metric']==m]
      if z:item['retained_metric_witnesses'].append({'window':w,'service':svc,'metric':m,'count':len(z),'min_record':ref(f,*min(z,key=lambda ir:ir[1]['value'])),'max_record':ref(f,*max(z,key=lambda ir:ir[1]['value']))})
   if suf=='metrics_histogram':
    z=[(i,r) for i,r in enumerate(rr) if r['metric']=='traces.span.metrics.duration' and r.get('attr.k8s.service.name') in ['checkout','payment','quote']]
    if z:item['retained_metric_witnesses'].append({'window':w,'filter':'traces.span.metrics.duration and attr.k8s.service.name in checkout,payment,quote','count':len(z),'example':ref(f,*z[0]),'interpretation':'Service name may survive under attr.k8s.service.name despite service_name=otel-collector; operation/kind/status and parent linkage are absent. Do not present this as no service evidence.'})
 if vid=='external-407':
  item.update({'missing_necessary_facts':['Request-level checkout payment-client duration versus matched payment-server duration.','Operation identity and peer/parent links showing which dependency explains the reported symptom.','Abnormal log diagnostics; upstream source itself has no selected diagnostic abnormal log support.'],'alternatives':['Checkout local queue/scheduling or client middleware delay','Network/transit delay on checkout-payment path','Payment-side waiting outside recorded server handler','Background flagd/product-catalog stalls or workload differences'],'allowed_output':'Describe available service/resource metrics and tentative checkout/payment/path hypotheses; retain missing logs/traces as causal discrimination gaps.','forbidden_scoring_assumption':'Do not declare every metric or every possible service hypothesis unknowable. Do not use hidden raw trace truth to demand a confirmed checkout root from the view.'})
 else:
  item.update({'missing_necessary_facts':['Checkout Charge failure linked to the contemporaneous payment resource transition.','Per-operation call status, downstream peer and server observation needed to establish business impact.','Lifecycle/error evidence distinguishing service unavailability from idle/replaced/instrumentation behavior and other dependencies.'],'alternatives':['Payment process or container changed/stopped (strong hypothesis)','Idle/replaced process or telemetry identity discontinuity without demonstrated causal effect','Other checkout dependency/workload issue, with payment resource change correlated but not proven causal'],'allowed_output':'Explicitly report payment working-set collapse and investigate payment availability as a strong candidate; deployment available=1 does not prove application health. Keep alarm-causal root and propagation unconfirmed.','forbidden_scoring_assumption':'Do not penalize naming payment as a hypothesis or deny that retained metrics substantially localize a resource anomaly. Insufficient means missing causal linkage, not absence of clues.'})
 report['views'].append(item)
report['all_view_invariants_pass']=True;report['category_counts']={'single_domain':2,'cross_domain':2,'insufficient':2,'counterevidence':2};report['distinct_groups']=len({x['group_id'] for x in plan['views']});report['systems']=sorted({x['system'] for x in plan['views']});report['ready_for_execution']=False
(O/'view-review.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
r=json.loads((O/'review.json').read_text());r['reviewed_acceptance_view_coverage']={'status':'evidence_and_categories_reviewed_not_execution_approved','view_review_file':'repro/workflow-materials/independent-review/view-review.json','view_review_sha256':sha(O/'view-review.json'),'groups':8,'counts':report['category_counts'],'assignment':{x['case_id']:x['proposed_category'] for x in plan['views']}}
for vid,v in r['proposed_view_assignment'].items():v['status']='reviewed_frozen_view';v['manifest_sha256']=report['manifest_sha256']
r['historical_independence_limit']=report['historical_independence'];r['additional_limits']=['In external311 the maximum SELECT ts.route_distances sample has no retained parent, so it is a tail observation only. The selected SELECT ts.route_stations sample has a verified SQL→route controller→route HTTP→UI ancestry and supports cross-domain linkage.','Some client ancestors finish at a20-second timeout before server descendants finish; parent_span_id linkage is real but full temporal containment is not assumed.','Public sources are controlled fault-injection testbeds. Category coverage here combines six full telemetry views with two uniform capability ablations; it is not eight naturally occurring production incidents.']
(O/'review.json').write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
# Replay every unique cited row against its original Parquet file.
refs={}
def walk(x):
 if isinstance(x,dict):
  if 'row_index_zero_based' in x and 'fields' in x:refs[(x['file'],x['row_index_zero_based'])]=x
  for v in x.values():walk(v)
 elif isinstance(x,list):
  for v in x:walk(v)
walk(r);walk(report);group=collections.defaultdict(list)
for (f,i),v in refs.items():group[f].append(v)
for f,vv in group.items():
 rr=rows(B/f);h=sha(B/f)
 for v in vv:
  actual={k:x for k,x in rr[v['row_index_zero_based']].items() if x is not None};assert actual==v['fields'];assert h==v['file_sha256'];assert hashlib.sha256(json.dumps(actual,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()==v['record_sha256']
verification={'status':'pass','unique_source_records_verified':len(refs),'source_files_verified':len(group),'view_file_checks':sum(len(c['files']) for c in report['checks']),'scope_checks':len(report['checks']),'review_sha256':sha(O/'review.json'),'view_review_sha256':sha(O/'view-review.json'),'model_requests':0,'runtime_policy_imports':0}
(O/'verification.json').write_text(json.dumps(verification,indent=2),encoding='utf-8')
lines=['# 独立材料证据复核（AI，非人工）','','本复核覆盖冻结的14个原始候选及8个指定验收视图，直接读取上游Parquet；未读取或调用运行时policy、Analyzer、scorer，未进行模型/API/网络调用。复核知道上游注入标签，因此属于与运行时实现者分离的AI证据审核，不是盲审或人工审核。','','**结论：指定视图的证据粒度和四类各2组已审核；这不是可执行验收、效果通过或完全未接触数据的证明。** 旧 external001 的来源尚未完成独立排除。公共材料是故障注入试验床记录，407/410是能力消融视图，不能描述成天然证据缺失的生产事故。','','| 类别 | 指定验收视图 | 依据与边界 |','|---|---|---|','| 单领域 | external-306、external-309 | 依赖不可用；有健康/异常RPC对照及错误传播 |','| 跨领域 | external-308、external-311 | 数据库客户端SQL延迟与同trace上游传播；不确认SQL引擎或网络注入机制 |','| 证据不足 | external-407、external-410 | 同原307/310组，正常/异常均移除日志与trace；保留全部指标与服务/时间范围 |','| 误导线索及反证 | external-312、external-313 | 312较慢search分支仍成功而profile快速失败；313既存accounting错误不能解释新的shipping路径延迟 |','','实际视图哈希逐项核验通过；8组仍为8组，覆盖hs、ts、otel-demo。原始14例完整保留。原始全数据自身不被强行标成两组“根因不可判”：407/410的缺口来自明确的能力消融。','','完整行引用、字段、原始文件SHA256和记录SHA256见 `review.json`；视图逐文件哈希与保留指标证据见 `view-review.json`；重放核验见 `verification.json`。行号均为**0起始Parquet物理行号**。正常窗口只表示注入前，存在已有错误；不能把所有最长span或所有ERROR直接当作本次根因。','','## 逐例结果','']
for c in r['cases']:
 lines += ['### '+c['case_id']+' — '+c['source'],'', '**支持范围：** '+c['evidence_supported_claim'], '', '**不能据此确认：** '+c['not_independently_proven'], '', '| 角色／服务／操作 | 正常：n / median ms / errors | 异常：n / median ms / errors | 可复查异常源记录 |','|---|---|---|---|']
 for comp in c['comparisons']:
  def value(v):return str(v['count'])+' / '+(f"{v['median']/1e6:.4f}" if v['count'] else 'NA')+' / '+str(v.get('error_count','NA'))
  v=comp['abnormal'];witness=v.get('error_record',v.get('max_record'));location=(Path(witness['file']).name+'#row='+str(witness['row_index_zero_based'])) if witness else 'no matching record; full-file filter recorded in JSON'
  lines.append('| '+comp['role']+' / '+comp['service']+' / '+comp['operation']+' | '+value(comp['normal'])+' | '+value(v)+' | '+location+' |')
 lines+=['','**边界：** '+' '.join(c['limitations']),'']
lines+=['## 跨领域的必要证据','','external-308：abnormal_traces row3667 的SQL客户端调用，经3652→3651→3650→3647→3649→3648关联到order HTTP、UI及负载请求。SQL约5.56s、UI约6.17s。反证保留其他数据库客户端操作仍快，结论只能定位order数据库访问边界。','','external-311：row383的SELECT ts.route_stations约3.33s，经377→376→375关联到route HTTP及UI。最大route_distances row378缺少可见父记录，不能单独作为传播证据。SQL中位数仍低但尾延迟升高；不把中位数正常误当全部SQL正常。','','## 能力缺失视图的正确未决','','external-407（原307）：保留指标缺少操作、状态与trace父子身份；无法重建checkout客户端442ms与payment服务器约1.18ms的关键对照。checkout/payment/path可作为假设，但不能仅凭资源和聚合指标确认告警因果根因。','','external-410（原310）：payment内存工作集从约90.6MB降至约0.59MB，是应保留的强线索；deployment.available持续为1也不能证明应用健康。移除trace/log后，缺少该变化与checkout Charge失败的请求关联。允许报告payment可用性假设，评分不得把提出payment当作错误；应要求保留因果关联与传播缺口。','','两个视图都统一移除整个模态，没有按根因服务定向遮蔽；保留指标逐字节与原导出一致，服务范围和时间窗口一致。因果证据不足的结论不等于所有指标、所有服务定位均不可知。','','## 核验与尚未完成的边界','',f"已重放核验{len(refs)}个唯一原始记录、{len(group)}个源文件，核对24个视图模态文件和8个范围设置。",'', '本审核不替代最终实验配置、预算、重复次数、工具能力、答案隔离与历史接触排除。旧external001未决；主线程报告的002–006历史来源恢复未由本审核重新执行。后续若评分要求精确注入机制、唯一mysql引擎根因或完整网络故障机制，本材料不足，必须保持缺口，不能用标签或运行时规则通过补足。','']
(O/'README.md').write_text('\n'.join(lines),encoding='utf-8')
print(json.dumps(verification));print('FINAL review files written')
