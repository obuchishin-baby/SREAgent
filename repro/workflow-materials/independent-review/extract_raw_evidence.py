from pathlib import Path
import json,hashlib,collections,statistics,re
import pyarrow as pa,pyarrow.parquet as pq
BASE=Path.cwd();OUT=BASE/'artifacts/workflow-evaluation/preparation/independent-review'
SEL=json.loads((BASE/'repro/workflow-materials/selection-v1.json').read_text())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def norm(r):return {k:v for k,v in r.items() if v is not None}
def ref(f,i,r):
 r=norm(r);return {'file':f.relative_to(BASE).as_posix(),'file_sha256':sha_cache[str(f)],'row_index_zero_based':i,'record_sha256':hashlib.sha256(json.dumps(r,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest(),'fields':r}
def rows(f):
 t=pq.read_table(f)
 for i,x in enumerate(t.schema):
  if pa.types.is_timestamp(x.type): t=t.set_column(i,x.name,t.column(i).cast(pa.string()))
 return t.to_pylist()
def stats(xs):
 xs=sorted(xs);return {'n':len(xs),'min':xs[0],'median':statistics.median(xs),'p95_nearest_rank':xs[max(0,(95*len(xs)+99)//100-1)],'max':xs[-1]}
sha_cache={};allout=[]
for c in SEL['candidates']:
 p=BASE/'artifacts/workflow-evaluation/preparation/raw/cases'/c['name']; root=c['root_services'][0]
 item={'case_id':c['anonymous_case_id'],'source':c['name'],'split':c['split'],'root_label':root,'optional_labels':c['optional_services'],'fault_type_label':c['chaos_types'],'group_id':c['group_id'],'env':json.loads((p/'env.json').read_text()),'files':{},'windows':{}}
 label=json.loads((p/'label.json').read_text());item['label']=label
 for f in p.iterdir():
  if f.is_file():sha_cache[str(f)]=sha(f);item['files'][f.name]={'sha256':sha_cache[str(f)],'bytes':f.stat().st_size}
 for w in ['normal','abnormal']:
  data={};item['windows'][w]=data
  f=p/(w+'_traces.parquet');rs=rows(f);data['trace_count']=len(rs);groups=collections.defaultdict(list);byid={r['span_id']:(i,r) for i,r in enumerate(rs)}
  for i,r in enumerate(rs):groups[(r['service_name'],r['span_name'],r.get('attr.span_kind'))].append((i,r))
  gs=[]
  for key,rr in groups.items():
   du=stats([r['duration'] for _,r in rr]);errors=[(i,r) for i,r in rr if r.get('attr.status_code')=='Error' or (r.get('attr.http.response.status_code') or 0)>=500]
   exemplar=max(rr,key=lambda ir:ir[1]['duration']);ei,er=exemplar
   g={'service':key[0],'operation':key[1],'kind':key[2],'duration_ns':du,'error_count':len(errors),'slowest':ref(f,ei,er),'first':ref(f,*rr[0])}
   if errors:g['error_example']=ref(f,*errors[0])
   par=byid.get(er.get('parent_span_id'))
   if par:g['slowest_parent']=ref(f,*par)
   children=[(i,r) for i,r in enumerate(rs) if r.get('parent_span_id')==er['span_id'] and r['trace_id']==er['trace_id']]
   if children:g['slowest_children']=[ref(f,*ch) for ch in sorted(children,key=lambda ir:-ir[1]['duration'])[:5]]
   gs.append(g)
  data['trace_groups']=sorted(gs,key=lambda g:-g['duration_ns']['max'])
  f=p/(w+'_logs.parquet');rs=rows(f);data['log_count']=len(rs);data['log_service_levels']=dict(collections.Counter(r['service_name']+'|'+str(r.get('level')) for r in rs));lg=collections.defaultdict(list)
  for i,r in enumerate(rs):
   message=r.get('message',''); relevant=root in str(r) or r.get('level') in ['ERROR','WARN','FATAL','Error','Warning'] or re.search('refused|timed out|timeout|unavailable|connection reset|Hikari|SQLException|Communications link',message,re.I)
   if relevant:
    signature=re.sub(r'\b[0-9a-f]{8,}\b|\b\d+\b','<n>',message)[:500]
    lg[(r['service_name'],str(r.get('level')),signature)].append((i,r))
  data['log_groups']=[{'service':k[0],'level':k[1],'signature':k[2],'count':len(v),'example':ref(f,*v[0]),'last':ref(f,*v[-1])} for k,v in sorted(lg.items(),key=lambda kv:-len(kv[1]))[:100]]
  mg=collections.defaultdict(list)
  for suffix in ['metrics','metrics_sum','metrics_histogram']:
   f=p/(w+'_'+suffix+'.parquet');rs=rows(f);data[suffix+'_count']=len(rs)
   data[suffix+'_names']=sorted(set(r['metric'] for r in rs))
   for i,r in enumerate(rs):
    metric=r['metric'];svc=r['service_name']
    if svc==root or re.search('hikari|pool|db\.|sql|jvm.gc|restart|container.status|pod.phase',metric,re.I):
     mg[(svc,metric,suffix)].append((f,i,r))
  data['metric_groups']=[]
  for (svc,m,suf),v in mg.items():
   g={'service':svc,'metric':m,'source_kind':suf,'count':len(v),'first':ref(*v[0]),'last':ref(*v[-1])}
   if 'value' in v[0][2]:
    g['values']=stats([r['value'] for _,_,r in v]);g['max_record']=ref(*max(v,key=lambda fir:fir[2]['value']))
   else:g['max_record']=ref(*max(v,key=lambda fir:fir[2].get('max') or 0))
   data['metric_groups'].append(g)
 (OUT/(c['anonymous_case_id']+'-raw-summary.json')).write_text(json.dumps(item,ensure_ascii=False,indent=2),encoding='utf-8')
 print(c['anonymous_case_id'],root,'traces',[(w,item['windows'][w]['trace_count']) for w in item['windows']],flush=True)
 allout.append({k:v for k,v in item.items() if k!='windows'})
(OUT/'inventory.json').write_text(json.dumps(allout,ensure_ascii=False,indent=2),encoding='utf-8')
