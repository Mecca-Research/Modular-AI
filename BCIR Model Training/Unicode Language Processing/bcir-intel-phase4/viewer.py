"""Build the standalone Phase 4 viewer after tables.py. No runtime dependencies."""

import argparse
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def records(path):
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def build():
    counts = {
        "inference": 56,
        "startup": 28,
        "training": 24,
        "profiles": 144,
        "latency": 168,
        "longer": 18,
    }
    data = {}
    for table, count in counts.items():
        rows = records(HERE / (table + ".csv"))
        if len(rows) != count:
            raise ValueError(f"unexpected row count in {table}")
        data[table] = rows
    data["curves"] = {}
    for seed in (101, 202, 303):
        for arm in ("control", "stable"):
            key = f"{seed}-{arm}"
            path = HERE / f"longer/norm-{key}.json"
            source = json.loads(path.read_bytes())
            if any(len(source[field]) != 360 for field in ("loss", "norm")):
                raise ValueError("incomplete trace for " + key)
            if any(v <= 0 for v in source["norm"]):
                raise ValueError("log scale requires strictly positive gradient norms")
            data["curves"][key] = {
                field: source[field] for field in ("loss", "norm", "events")
            }
    packed = json.dumps(data, separators=(",", ":"), allow_nan=False).replace(
        "<", r"\u003c"
    )
    return PAGE.replace("__DATA__", packed).encode("utf-8")


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>BCIR · Intel CPU Phase 4</title>
<style>
:root{color-scheme:light;--ink:#102d3e;--sub:#486373;--muted:#e6edf0;--line:#d5e0e4;--a:#006c65;--b:#9e5209;--high:#e1f5ef;--paper:#f2f6f7}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums}
.container{width:min(1200px,94%);margin:auto}
header{background:#102d3e;color:white;border-top:5px solid #23b59e}
.brand,.label,th,.eyebrow{font-size:.75rem;font-weight:680;letter-spacing:.055em;text-transform:uppercase}
.brand{color:#7be0d2;letter-spacing:.14em}
h1{font-size:clamp(1.65rem,4vw,2.55rem);letter-spacing:-.035em;margin:4px 0;line-height:1.18}
h2{font-size:1.4rem;letter-spacing:-.02em;line-height:1.3;margin:0}
p{margin:4px 0 0}
header p{color:#c1d5dc;font-size:.9rem}
.head,.intro,.controls,.legend{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.head{padding:26px 0 23px}
.chip{border:1px solid #496c80;color:#b9d8de;padding:6px 12px;border-radius:6px;font-size:.8rem}
nav{display:grid;grid-template-columns:repeat(4,1fr);gap:4px;padding:0}
button,select,input{font:inherit;cursor:pointer}
button{border:0;border-radius:7px 7px 0 0;background:#1f4052;color:#dfeef0;padding:12px 5px;font-weight:600}
button:hover{background:#295168}
button[aria-pressed=true]{background:var(--paper);color:var(--ink)}
button:focus-visible,select:focus-visible,input:focus-visible{outline:3px solid #e89a32;outline-offset:2px}
main{padding:27px 0 0}
.intro p,.note,footer,.small{color:var(--sub);font-size:.88rem}
.controls{gap:12px;justify-content:flex-start;margin-top:16px}
label{display:flex;flex-direction:column;gap:4px;min-width:0;font-size:.8rem;color:var(--sub);font-weight:600}
select{font-size:.92rem;color:var(--ink);padding:9px 30px 9px 10px;background:white;border:1px solid #afc5cf;border-radius:7px;min-height:42px}
.metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:18px 0}
.metrics>div,.card{border:1px solid var(--line);border-radius:11px;background:white}
.metrics>div{padding:15px 18px;overflow-wrap:anywhere}
.metrics>div:first-child{background:var(--high);border-color:#c0e4dd}
.label,th{color:var(--sub)}
.kpi{font-size:clamp(1.22rem,2.25vw,1.9rem);font-weight:660;letter-spacing:-.03em}
.kpi:first-child,.metrics>div:first-child .kpi,.teal{color:var(--a)}
.amber{color:var(--b)}
.card{overflow:hidden;margin-top:14px}
table{border-collapse:collapse;width:100%;font-size:.92rem}
th,td{text-align:right;padding:13px 14px}
td{border-top:1px solid var(--muted)}
th{background:#f8fafb}
th:first-child,td:first-child,.measure{text-align:left}
td:first-child{font-weight:630}
tr:hover td{background:#f5faf9}
.ref td{background:#fff9f1}
.measure{width:32%}
.gauge{display:grid;grid-template-columns:1fr 76px;gap:9px;align-items:center;text-align:right;font-weight:630}
.track{background:#eaf0f3;border-radius:3px;height:10px}
.track span{display:block;background:#658294;border-radius:3px;height:100%}
.ref .track span{background:#ca7726}
.lead .track span{background:var(--a)}
.lead .gauge{color:var(--a)}
small{display:block;font-size:.79rem;font-weight:400;color:var(--sub)}
.note{margin:12px 0}
footer{padding:20px 0 28px;border-top:1px solid var(--line);margin-top:26px}
details{margin-top:16px}
summary{cursor:pointer;color:var(--a);font-weight:650}
.plot{padding:14px 17px}
.chart{display:block;width:100%}
.legend{justify-content:flex-start;font-size:.86rem;font-weight:600;gap:22px}
.legend span:before{content:"";display:inline-block;width:18px;border-top:3px solid;margin:0 7px 3px 0}
.legend span:first-child:before{border-top-style:dashed}
.scrub{display:grid;grid-template-columns:auto 1fr;align-items:center;gap:14px;padding:5px 0}
input{accent-color:var(--a);width:100%;margin:0}
[hidden]{display:none!important}
@media(max-width:900px){
table{font-size:.84rem}th,td{padding:12px 7px}th{font-size:.68rem}
.gauge{grid-template-columns:1fr 65px}.measure{width:29%}
.metrics>div{padding:12px}
}
@media(max-width:730px){
.container{width:min(96%,calc(100% - 24px))}
.head{padding:20px 0 17px}.chip{display:none}
nav{gap:3px}button{font-size:.82rem;padding:13px 2px}
main{padding-top:20px}
.controls{gap:9px}.controls label{flex:1 1 215px}
select{max-width:100%;padding:8px 3px;font-size:.87rem}
.metrics{grid-template-columns:1fr 1fr;gap:8px;margin:14px 0}
.metrics>div:first-child{grid-column:span 2}
.label{font-size:.68rem}.small{font-size:.8rem}.kpi{line-height:1.4}
table,tbody{display:block}
thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
tr{display:grid;grid-template-columns:1fr 1fr;padding:11px 12px;gap:6px 12px}
tbody tr+tr{border-top:1px solid var(--line)}
tbody tr:nth-child(even){background:#f8fafb}
td{padding:0;border:0;text-align:left;min-width:0;overflow-wrap:anywhere}
td[data-head]:before{content:attr(data-head);display:block;color:var(--sub);font-size:.72rem}
td:first-child,td.measure{grid-column:span 2;font-size:.95rem;width:auto}
td:first-child small{display:inline;margin-left:7px}
.ref,.ref td{background:#fff9f1!important}
.plot{padding:12px 8px}.legend{gap:10px;font-size:.8rem}
}
@media print{
header{color:var(--ink);background:white}
nav,.chip,.scrub{display:none}header p,.brand{color:var(--sub)}
tr,.metrics,.plot{break-inside:avoid}
}
</style>
</head>
<body>
<header>
<div class="container">
  <div class="head"><div>
    <div class="brand">BCIR &nbsp; / &nbsp; CPU research</div>
    <h1>Intel driver · Phase 4</h1>
    <p>Xeon Platinum 8573C guest · 2 CPUs used · FP32</p>
  </div><span class="chip">24 script profiles &nbsp; / &nbsp; 3 training seeds</span></div>
  <nav aria-label="Study views">
    <button aria-pressed="true" data-view="infer">Inference</button>
    <button aria-pressed="false" data-view="train">Training</button>
    <button aria-pressed="false" data-view="profiles">Profiles</button>
    <button aria-pressed="false" data-view="wg">WG11</button>
  </nav>
</div>
</header>
<main class="container">
<section id="infer">
  <div class="intro"><div><h2>Full-model inference</h2>
  <p>B0 at seed 101, step 120. Each sequence has 256 positions. Lower latency is better.</p></div></div>
  <div class="controls">
    <label>Sequences per call<select id="batch"><option>1</option><option>2</option><option>4</option><option selected>8</option></select></label>
    <label>Input panel<select id="panel"><option value="corpus">Corpus · 320 windows</option><option value="profiles">Profiles · 24 prompts</option></select></label>
    <label>Output<select id="output"><option value="owned">Owned buffer</option><option value="raw">Raw call</option></select></label>
  </div><div id="ireport"></div>
</section>
<section id="train" hidden>
  <div class="intro"><div><h2>Full-model training</h2>
  <p>B0 · Six GQA blocks · 120 AdamW updates per run. Higher throughput is better.</p></div></div>
  <div class="controls">
    <label>Training run<select id="run"><option value="all">All three seeds</option><option>101</option><option>202</option><option>303</option><option value="adapt">24-profile adaptation</option></select></label>
    <label>Evaluation panel<select id="test"><option value="test_bcir">BCIR test</option><option value="test_gpt">GPT test</option><option value="dev">Development</option><option value="script">Profile prompts</option></select></label>
  </div><div id="treport"></div>
</section>
<section id="profiles" hidden>
  <div class="intro"><div><h2>Script-level comparisons</h2>
  <p>One prompt per profile. Each inference uses 256 positions, with padding excluded from accuracy.</p></div></div>
  <div class="controls">
    <label>Experiment<select id="mode"><option value="latency">Common checkpoint</option><option value="adaptation">Before and after adaptation</option></select></label>
    <label>Backend<select id="arm"></select></label>
    <label>Order<select id="sort"><option value="script">Script name</option><option value="time">Slowest first</option><option value="loss">Highest cross entropy</option></select></label>
  </div><div id="preport"></div>
</section>
<section id="wg" hidden>
  <div class="intro"><div><h2>Shared gradients in WG11</h2>
  <p>Normalized control and stable tied derivative. Training continues through update 360 with optimizer state intact.</p></div></div>
  <div class="controls">
    <label>Seed<select id="seed"><option>101</option><option>202</option><option>303</option></select></label>
    <label>Trace<select id="quantity"><option value="norm">Gradient norm · log scale</option><option value="loss">Training loss · linear scale</option></select></label>
    <label>Endpoint panel<select id="endpoint"><option value="test_bcir">BCIR test</option><option value="test_gpt">GPT test</option><option value="dev">Development</option></select></label>
  </div>
  <div class="card plot">
    <div class="legend"><span class="amber">Control</span><span class="teal">Stable</span></div>
    <div id="plot"></div>
    <label class="scrub">Inspect update<input type="range" id="step" min="1" max="360" value="240"></label>
    <div id="readout" aria-live="polite"></div>
  </div><div id="wreport"></div>
</section>
<noscript>This local viewer needs JavaScript. The accompanying CSV files contain the measurements.</noscript>
</main>
<footer class="container">Offline study · Phase 4 experimental paths remain opt-in. Timings describe this virtualized host and worker budget. Target accuracy measures next-token prediction.</footer>
<script type="application/json" id="data">__DATA__</script>
<script>
"use strict";
const D=JSON.parse(document.getElementById("data").textContent);
const names={phase3:"Phase 3 · GCC",gcc:"Phase 4 · GCC",icx:"Phase 4 · ICX",onednn:"oneDNN",onemkl:"oneMKL · packed",rawmkl:"oneMKL · plain",openvino:"OpenVINO"};
const scripts={Latn:"Latin",Grek:"Greek",Cyrl:"Cyrillic",Armn:"Armenian",Geor:"Georgian",Hebr:"Hebrew",Arab:"Arabic",Syrc:"Syriac",Thaa:"Thaana",Nkoo:"NKo",Deva:"Devanagari",Beng:"Bengali",Guru:"Gurmukhi",Gujr:"Gujarati",Orya:"Odia",Taml:"Tamil",Telu:"Telugu",Knda:"Kannada",Mlym:"Malayalam",Sinh:"Sinhala",Thai:"Thai",Laoo:"Lao",Tibt:"Tibetan",Hang:"Hangul"};
const $=id=>document.getElementById(id);
const val=id=>$(id).value;
const f=(x,d=2)=>Number(x).toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});
const n=x=>f(x,0), pct=x=>f(100*x)+"%", ratio=x=>f(x,3)+"×";
const sign=(x,d=3)=>(x>0?"+":"")+f(x,d);
const sum=(rows,k)=>rows.reduce((s,r)=>s+Number(r[k]),0);
const mean=(rows,k)=>sum(rows,k)/rows.length;
const kpis=items=>'<div class="metrics">'+items.map(([label,value,info])=>'<div><div class="label">'+label+'</div><div class="kpi">'+value+'</div><div class="small">'+info+'</div></div>').join("")+'</div>';
const note=text=>'<p class="note">'+text+'</p>';
const gauge=(value,max,dp)=>'<div class="gauge"><div class="track"><span style="width:'+100*value/max+'%"></span></div>'+f(value,dp)+'</div>';
function table(labels,rows,bar=-1){
  const h=labels.map((t,i)=>'<th scope="col" class="'+(i===bar?'measure':'')+'">'+t+'</th>').join("");
  const body=rows.map(({style="",cells})=>'<tr class="'+style+'">'+cells.map((cell,i)=>'<td class="'+(i===bar?'measure':'')+'"'+(i?' data-head="'+labels[i]+'"':'')+'>'+cell+'</td>').join("")+'</tr>').join("");
  return '<div class="card"><table><thead><tr>'+h+'</tr></thead><tbody>'+body+'</tbody></table></div>';
}
function highlight(row,first){
  return (row.arm==='phase3'?'ref ':'')+(row===first?'lead':'');
}

function infer(){
  const b=val("batch"),owned=val("output")==="owned";
  const rows=D.inference.filter(r=>r.batch===b&&r.panel===val("panel")).map(r=>{
    const s=D.startup.find(x=>x.batch===b&&x.arm===r.arm);
    return {...r,s,ms:Number(owned?r.p50_ms:r.borrowed_or_native_p50_ms)};
  }).sort((a,b)=>a.ms-b.ms);
  const ref=rows.find(r=>r.arm==="phase3"),first=rows[0],max=rows[rows.length-1].ms;
  $("ireport").innerHTML=kpis([
    ["Lowest median",f(first.ms)+" ms",names[first.arm]+" per batch"],
    ["Phase 4 · GCC",ratio(ref.ms/rows.find(r=>r.arm==="gcc").ms),"Speed relative to Phase 3"],
    ["Targets",n(ref.tokens),n(ref.groups)+" batches × "+ref.repetitions+" timing passes"]
  ])+table(["Backend","Median ms","Speed vs P3","Top 1","Nats / token","Top 1 changes"],
    rows.map(r=>({style:highlight(r,first),cells:[names[r.arm],gauge(r.ms,max,3),ratio(ref.ms/r.ms),pct(r.top1),f(r.nats,4),n(r.tokens-r.agree)]})),1)
    +note("Medians pool warm batches across three passes. Speed divides the Phase 3 median by each backend’s median. Top 1 changes count predictions that differ from the historical engine on scored tokens, including changes between two wrong answers.")
    +note(owned?"All outputs belong to the caller. OpenVINO includes an explicit copy of its borrowed logits.":"OpenVINO returns borrowed logits, valid until the next call. The other paths return owned outputs.")
    +'<details><summary>Startup and accuracy checks</summary>'
    +table(["Backend","Binding ms","Setup ms","First call ms","Correct","Max logit error"],
      rows.map(r=>({cells:[names[r.arm],f(r.s.bind_ms),f(r.s.setup_ms),f(owned?r.s.first_owned_ms:r.s.first_ms),n(r.correct),Number(r.max_error).toExponential(2)]})))
    +note("Startup medians use three sessions at this batch size. Binding includes library loading or compiler checks. Setup includes model initialization. First call always uses the first profile prompts, regardless of panel. The accuracy columns use the selected panel once.")+'</details>';
}
function train(){
  const run=val("run"),panel=val("test"),adapt=run==="adapt",script=panel==="script";
  const rows=Object.keys(names).filter(a=>a!=="openvino").map(arm=>{
    const group=D.training.filter(r=>r.arm===arm&&(run==="all"?r.run!=="adapt":r.run===run));
    const seen=sum(group,"tokens_seen"),seconds=sum(group,"seconds");
    return {arm,seen,seconds,tps:seen/seconds,
      acc:mean(group,script?"top1":panel+"_acc"),ce:mean(group,script?"nats":panel+"_ce"),
      opt:mean(group,"optimizer_ms"),runs:group.length};
  }).sort((a,b)=>b.tps-a.tps);
  const ref=rows.find(r=>r.arm==="phase3"),first=rows[0],gcc=rows.find(r=>r.arm==="gcc");
  $("treport").innerHTML=kpis([
    ["Highest throughput",n(first.tps)+" tokens/s",names[first.arm]],
    ["Phase 4 · GCC",ratio(gcc.tps/ref.tps),"Throughput vs Phase 3"],
    ["Tokens per backend",n(ref.seen),ref.runs+" × 120 updates · "+(adapt?"1":"8")+" × 256"]
  ])+table(["Backend","Tokens / s","Speed vs P3","Seconds","Top 1","Nats / token"],
    rows.map(r=>({style:highlight(r,first),cells:[names[r.arm],gauge(r.tps,first.tps,0),ratio(r.tps/ref.tps),f(r.seconds),pct(r.acc),f(r.ce,4)]})),1)
    +note(adapt?"Each run resets AdamW on the same seed 101 checkpoint. Five passes cycle 24 short frames. Prompt testing uses different wording with names and places.":"Timing covers forward loss, backward pass and AdamW. Throughput divides all processed tokens by total update time. Scores use final checkpoints on the same historical engine. The pooled view averages endpoint scores over seeds 101, 202 and 303.")
    +note("The Intel libraries replace dense matrix products inside B0. The optimizer and remaining computation are shared. OpenVINO is evaluated for inference only.");
}
function armOptions(){
  const selected=val("arm")||"gcc";
  const choices=Object.keys(names).filter(a=>val("mode")==="latency"||a!=="openvino");
  $("arm").innerHTML=choices.map(arm=>'<option value="'+arm+'">'+names[arm]+'</option>').join("");
  $("arm").value=choices.includes(selected)?selected:"gcc";
}
function profiles(){
  const adapt=val("mode")==="adaptation",arm=val("arm");
  const rows=(adapt?D.profiles:D.latency).filter(q=>q.arm===arm).map(r=>{
    const before=D.latency.find(q=>q.arm==="phase3"&&q.profile===r.profile);
    return {...r,before,ms:Number(adapt?r.p50_training_ms:r.p50_ms),name:scripts[r.profile]};
  });
  const max=Math.max(...rows.map(r=>r.ms)),targets=sum(rows,"tokens"),correct=sum(rows,"correct");
  const old=sum(rows.map(r=>r.before),"correct");
  function nats(before){
    return rows.reduce((s,r)=>s+r.tokens*(before?r.before.nats:r.nats),0)/targets;
  }
  rows.sort((a,b)=>val("sort")==="time"?b.ms-a.ms:val("sort")==="loss"?b.nats-a.nats:a.name.localeCompare(b.name,"en"));
  const latency=adapt?"Update ms":"Inference ms";
  const headings=adapt?["Script",latency,"Before → after","Targets","Top 1 after","Δ nats / token"]:["Script",latency,"Speed vs P3","Correct / targets","Top 1","Nats / token"];
  $("preport").innerHTML=kpis([
    [adapt?"Correct targets · before → after":"Correct targets",adapt?n(old)+" → "+n(correct):n(correct)+" / "+n(targets),names[arm]+" · "+pct(correct/targets)+" top 1"],
    [adapt?"Δ nats / token":"Nats / token",adapt?sign(nats(false)-nats(true),4):f(nats(false),4),adapt?"After minus before":"Token-weighted mean"],
    ["Profiles",n(rows.length),adapt?"Five updates each":"Batch of one"]
  ])+table(headings,rows.map(r=>({cells:[r.name+'<small>'+r.profile+'</small>',gauge(r.ms,max,2),
    ...(adapt?[n(r.before.correct)+" → "+n(r.correct),n(r.tokens),pct(r.top1),sign(r.nats-r.before.nats,4)]:
      [ratio(r.before.p50_ms/r.ms),n(r.correct)+" / "+n(r.tokens),pct(r.top1),f(r.nats,4)])]})),1)
    +note(adapt?"Before uses the seed 101 checkpoint. After uses the selected backend’s adapted weights. Lower cross entropy is better. Update time is the median of five training steps on that script.":"Each script shows the median of three warm, owned-output calls. Speed uses the Phase 3 median on that same prompt.")
    +note("A single example gives limited evidence. Prompt lengths and tokenization vary across scripts. These numbers cannot establish language proficiency.");
}
function draw(){
  if($("wg").hidden)return;
  const seed=val("seed"),q=val("quantity"),log=q==="norm",step=+val("step");
  const data=["control","stable"].map(arm=>D.curves[seed+"-"+arm]);
  const traces=data.map(d=>d[q].map(x=>log?Math.log10(x):x));
  const ymin=Math.min(...traces.flat()),ymax=Math.max(...traces.flat());
  const lo=log?Math.floor(ymin):Math.floor(ymin*10)/10;
  const hi=Math.max(lo+.1,log?Math.ceil(ymax):Math.ceil(ymax*10)/10);
  const w=Math.max(265,$("plot").clientWidth),h=w<580?234:285;
  const left=55,right=w-13,top=15,bottom=h-26;
  const x=i=>left+(i-1)*(right-left)/359,y=v=>top+(hi-v)*(bottom-top)/(hi-lo);
  const description=(log?"Pre-clip gradient norm":"Training loss")+" across 360 updates for seed "+seed;
  let svg='<svg class="chart" role="img" aria-label="'+description+'" viewBox="0 0 '+w+' '+h+'" font-size="11" fill="#486373">';
  svg+='<rect x="'+x(240)+'" y="'+top+'" width="'+(right-x(240))+'" height="'+(bottom-top)+'" fill="#edf5f5"/>';
  const ticks=log?Math.max(1,Math.min(hi-lo,8)):4;
  for(let j=0;j<=ticks;j++){
    const v=lo+(hi-lo)*j/ticks;
    const label=log?(v>=6?(10**v).toExponential(0):Number((10**v).toPrecision(2)).toString()):f(v,2);
    svg+='<path d="M'+left+' '+y(v)+'H'+right+'" stroke="#deeaed"/><text text-anchor="end" x="'+(left-6)+'" y="'+(y(v)+4)+'">'+label+'</text>';
  }
  for(const i of [1,120,240,360]){
    svg+='<text text-anchor="middle" x="'+x(i)+'" y="'+(bottom+18)+'">'+i+'</text>';
  }
  const colors=["#9e5209","#006c65"];
  traces.forEach((a,j)=>{
    const points=a.map((p,i)=>x(i+1).toFixed(2)+","+y(p).toFixed(2)).join(" ");
    svg+='<polyline points="'+points+'" fill="none" stroke="'+colors[j]+'" stroke-width="1.8" '+(j?"":'stroke-dasharray="6 3"')+'/>';
  });
  svg+='<path d="M'+x(step)+' '+top+'V'+bottom+'" stroke="#102d3e" opacity=".6"/>';
  traces.forEach((a,j)=>{svg+='<circle cx="'+x(step)+'" cy="'+y(a[step-1])+'" r="4" fill="'+colors[j]+'" stroke="#fff"/>';});
  $("plot").innerHTML=svg+"</svg>";
  const event=data[0].events.includes(step)?" · Repeated first token":"";
  $("readout").innerHTML='<strong>Update '+step+'</strong> &nbsp; <span class="amber">Control '+f(data[0][q][step-1],5)+'</span> &nbsp; <span class="teal">Stable '+f(data[1][q][step-1],5)+'</span>'+event;
}
function wg(){
  const panel=val("endpoint");
  const rows=D.longer.filter(r=>r.seed===val("seed")).sort((a,b)=>a.step-b.step||a.arm.localeCompare(b.arm));
  $("wreport").innerHTML=note("The shaded interval extends Phase 3 by 120 updates. Use the slider to inspect any update. Each peak below covers the preceding 120 steps.")
    +table(["Step","Derivative","Peak norm","Top 1","Nats / token","Bits / byte"],
        rows.map(r=>({cells:[r.step,r.arm==="stable"?'<b class="teal">Stable</b>':'<b class="amber">Control</b>',f(r.segment_peak,3),pct(r[panel+"_acc"]),f(r[panel+"_ce"],5),f(r[panel+"_bpb"],5)]})))
    +note("Both derivatives use the same windows and learning rates. The stable path cancels the local derivative when the two prefix positions share the same embedding.");
  draw();
}
const render={infer,train,profiles,wg};
for(const b of document.querySelectorAll("nav button")){
  b.onclick=()=>{
    for(const other of document.querySelectorAll("nav button"))other.setAttribute("aria-pressed",String(other===b));
    for(const section of document.querySelectorAll("main section"))section.hidden=section.id!==b.dataset.view;
    render[b.dataset.view]();
  };
}
for(const field of document.querySelectorAll("select")){
  field.onchange=()=>{
    if(field.id==="mode")armOptions();
    render[field.closest("section").id]();
  };
}
$("step").oninput=draw;
window.addEventListener("resize",draw);
armOptions();
infer();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--check", action="store_true", help="Compare against the archived HTML"
    )
    args = ap.parse_args()
    path = HERE / "viewer.html"
    document = build()
    if args.check:
        if document != path.read_bytes():
            raise SystemExit("viewer differs from the measurements")
    else:
        path.write_bytes(document)
