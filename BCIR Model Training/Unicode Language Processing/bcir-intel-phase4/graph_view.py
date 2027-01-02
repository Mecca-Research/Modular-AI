"""Build an offline execution graph and storage explorer after graph_check.py --write."""

import argparse
import csv
from fractions import Fraction
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARMS = ("expanded", "sdpa", "expanded-bf16", "sdpa-bf16")
PLANS = ("nc0", "nc2048", "nc512", "nc192", "nc64", "fp16", "bf16", "s8")


def read(name):
    return json.loads((HERE / "graph" / (name + ".json")).read_bytes())


def build():
    with (HERE / "graph.csv").open(encoding="utf-8", newline="") as src:
        rows = list(csv.DictReader(src))
    expected = {(a, str(b), p) for a in ARMS + PLANS for b in (1, 8) for p in ("profiles", "text")}
    if len(rows) != len(expected) or {(r["arm"], r["batch"], r["panel"]) for r in rows} != expected:
        raise ValueError("graph.csv needs the complete comparison")
    # Intern repeated labels across all eight graphs. Keep the topology, timings
    # and port order separate so unmatched profile events remain visible.
    strings = {}

    def key(value):
        return strings.setdefault(str(value), len(strings))

    graphs = {}
    for b in (1, 8):
        for arm in ARMS:
            profile = read(f"{arm}-{b}")["profile"]
            nodes = []
            for n in profile["graph"]:
                meta = (
                    "name",
                    "layerType",
                    "runtimePrecision",
                    "outputLayouts",
                    "primitiveType",
                    "execOrder",
                )
                ports = n.get("input_ports", [])
                if ports and len(ports) != len(n["inputs"]):
                    raise ValueError("input port count")
                nodes.append(
                    [
                        *[key(n.get(k, "")) for k in meta],
                        [
                            key(x.strip())
                            for x in n.get("originalLayersNames", "").split(",")
                            if x.strip()
                        ],
                        [key(x) for x in n["inputs"]],
                        ports,
                    ]
                )
            events = [
                [key(e["name"]), key(e["status"]), key(e["group"]), e["real_us"], key(e["impl"])]
                for e in profile["rows"]
            ]
            graphs[f"{arm}-{b}"] = dict(nodes=nodes, events=events)
    images = {}
    for plan, data in read("plans").items():
        images[plan] = {
            "counts": data["counts"],
            "regions": [
                [
                    [[name, data["choices"][name]] for name in (r["left"], r["right"]) if name],
                    float(Fraction(r["bound"])),
                    float(Fraction(r["tolerance"])),
                ]
                for r in data["bounds"]
            ],
        }
    payload = dict(strings=list(strings), graphs=graphs, rows=rows, images=images)
    packed = json.dumps(payload, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    return PAGE.replace("__DATA__", packed).encode("utf-8")


PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>BCIR · Execution graphs and precision</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f2f6f7;color:#102d3e;font:15px/1.55 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main,.inner{width:min(1220px,94%);margin:auto}
header{background:#102d3e;color:white;border-top:5px solid #23b59e;padding:23px 0}
small,.tag,th{font-size:.77rem;font-weight:650;letter-spacing:.03em}
.tag,th{text-transform:uppercase;color:#486373}
header .tag{color:#7be0d2;letter-spacing:.1em}
h1,h2,h3,p{margin:0}h1{font-size:clamp(1.6rem,3vw,2.4rem);letter-spacing:-.03em}
p{margin:6px 0 12px;color:#486373;font-size:.9rem}
header p{color:#cadde3;margin:0}
h2{font-size:1.4rem;letter-spacing:-.02em;margin-top:20px}h3{font-size:1rem}
.controls,.filters{display:flex;flex-wrap:wrap;gap:10px;align-items:end}
.controls{margin:15px 0}
label{display:flex;flex-direction:column;gap:4px;color:#486373;font-size:.82rem;font-weight:600;min-width:0}
select,input,button{font:inherit;color:#102d3e;cursor:pointer;border:1px solid #b1c5cd;background:white;padding:8px;border-radius:7px}
input{cursor:text}button:hover,button[aria-pressed=true]{background:#006c65;color:white;border-color:#006c65}
:focus-visible{outline:3px solid #c16f14;outline-offset:2px}
.card{border:1px solid #d5e0e4;background:white;border-radius:11px;overflow:hidden;margin:12px 0}
table{border-collapse:collapse;width:100%;font-size:.88rem}td,th{padding:10px;text-align:right}
td:first-child,th:first-child{text-align:left}
td{border-top:1px solid #e5edf1}th{background:#f9fafb}
tr.active{background:#e1f5ef}
td button{padding:6px 10px;font-weight:620}
.pad{padding:16px}
.flex{flex:1 1 200px;min-width:0}
#pick{width:100%}
.chain{display:grid;grid-template-columns:1fr 1.3fr 1fr;gap:12px;margin-top:15px}
.chain>div{background:#f2f6f7;border-radius:9px;padding:13px;min-width:0;overflow-wrap:anywhere}
.chain .node{background:#e1f5ef}
.chain button{width:100%;text-align:left;margin-top:8px;white-space:normal}
small{display:block;color:inherit;font-weight:500}
code{font-size:.9em;font-weight:600}
dl{display:grid;grid-template-columns:auto 1fr;gap:5px 12px;margin:12px 0 0;font-size:.85rem}
dt{color:#47616b}dd{margin:0}
details{margin:11px 0 20px}summary{cursor:pointer;color:#006c65;font-weight:650}
.bar{display:flex;align-items:center;gap:8px}
.track{flex:1;background:#dce6ec;height:8px;border-radius:4px;min-width:40px}
.track i{background:#00877e;display:block;height:100%;border-radius:4px}
footer{border-top:1px solid #d5e0e4;margin:22px 0;padding-top:12px}
@media(max-width:930px){
th,td{font-size:.74rem;padding:9px 5px}.chain{grid-template-columns:1fr 1.2fr 1fr}
}
@media(max-width:790px){
.controls label,.filters label{flex:1 1 165px}
table,tbody{display:block}
thead{position:absolute;width:1px;height:1px;clip-path:inset(50%);overflow:hidden}
tr{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px;padding:10px}
tr+tr{border-top:1px solid #d5e0e4}
td{text-align:left;border:0;padding:0;overflow-wrap:anywhere;font-size:.85rem}
td:first-child{grid-column:1/-1}
td[data-label]:before{content:attr(data-label);display:block;font-size:.74rem;color:#486373}
.chain{grid-template-columns:1fr}.chain .node{order:-1}
.track{display:none}.pad{padding:11px}
}
</style></head>
<body>
<header><div class="inner"><div class="tag">BCIR &nbsp; / &nbsp; Intel CPU Phase 4</div>
<h1>Execution graphs and precision</h1>
<p>B0 · Seed 101 · 256 positions · Xeon Platinum 8573C guest</p></div></header>
<main>
<div class="controls">
<label>Batch size<select id="batch"><option>1</option><option>8</option></select></label>
<label>Scored panel<select id="panel"><option value="profiles">24 script prompts</option><option value="text">24 text windows</option></select></label>
<button id="runtime" aria-pressed="true">OpenVINO graph</button>
<button id="weights" aria-pressed="false">NC-3 storage</button>
</div>
<p id="context"></p>
<section id="ov">
<h2>From attention to CPU operations</h2>
<p>Expanded attention uses explicit score, mask, softmax and value operations. SDPA requests causal scaled dot-product attention directly. Select a graph to inspect how the plugin lowered it. A precision hint can produce a mixture of runtime types.</p>
<div id="compare"></div>
<p>Source and runtime counts cover ordered graph nodes. Executed and NOT_RUN count profiling events from one separate request on the first prompt batch. These counts need not match the node total. A NOT_RUN event has no independent execution in this trace. Source operations may share a fused result.</p>
<div class="card pad">
<h3 id="selected"></h3>
<p>Type part of a source or runtime name, such as <code>L0.context</code>. Group matches include fused operations. Select an input or a consumer to follow the graph beyond the current filter.</p>
<div class="filters">
<label class="flex">Name, type or implementation<input type="search" id="search"></label>
<label>Source group<select id="group">
<option value="">All groups</option><option value="attention" selected>Attention</option>
<option value="residual">Residual</option><option value="projection">Projection</option>
<option value="layout">Layout</option><option value="rope">RoPE</option>
<option value="rmsnorm">RMSNorm</option><option value="swiglu">SwiGLU</option>
<option value="embedding">Embedding</option><option value="runtime">Other runtime</option>
</select></label>
<label>Profile event<select id="status"><option value="">All statuses</option><option>EXECUTED</option><option>NOT_RUN</option><option>OPTIMIZED_OUT</option><option value="missing">Unmatched</option></select></label>
</div>
<p id="count" aria-live="polite"></p>
<label>Runtime node<select id="pick"></select></label>
<div id="chain" class="chain"></div>
</div>
<p>Source names come from <code>originalLayersNames</code>. The plugin can keep several source names on one node or report none. Group labels use exact tagged names. The graph view joins profile events by runtime name only. Input layouts are read from predecessor outputs. A layout list retains all output descriptors if the port cannot be resolved.</p>
<details><summary>Profiling coverage and unmatched events</summary><div id="coverage"></div></details>
</section>
<section id="nc" hidden>
<h2>How much storage does each error budget buy?</h2>
<p>NC-3 chooses encoded weight images at 19 projection boundaries. The budget is a fraction of each region’s conservative magnitude envelope. Three uniform controls change all 31 eligible tensors. The remaining 26 tensors stay in FP32.</p>
<div id="storage"></div>
<p>Bytes count serialized tensor payloads, including S8 row exponents. Restore time is the median of five in-memory FP32 reconstructions. All images then use the same FP32 GCC path. Smaller storage does not imply cheaper arithmetic.</p>
<div class="card pad" id="bounds"></div>
<details open><summary>What the bounds cover</summary>
<p>With RMSNorm scale bounded by γ and width 256, the normalized input’s 1-norm is at most 256γ. A projection’s reconstruction error is therefore bounded by 256γ times the largest absolute change in any weight. NC-3 minimizes payload bytes among the feasible choices.</p>
<p>Let A and B bound the two projections and let e₁ and e₂ bound their errors, with the inputs held fixed. Orthogonal rotation preserves the 2-norm. A scaled 64-dimensional attention score has error at most 8(B e₁ + A e₂). The SwiGLU product has bound 2B e₁ + A e₂ because the absolute SiLU derivative is at most two.</p>
<p>These real-valued local bounds cover weight reconstruction only. They do not propagate through the full model. The sampled logit errors below measure the complete graph, including finite-precision arithmetic.</p>
</details>
</section>
<h2>Numerical agreement</h2>
<p>At a scored position, let ε be the largest absolute logit difference from the NumPy FP64 reference. If its top two reference logits differ by more than 2ε, the winner is unchanged. This is a sufficient check for that sample. A stable winner can still be incorrect.</p>
<div id="accuracy"></div>
<footer><p>Offline study · FP64 evaluates the same FP32 checkpoint with higher arithmetic precision. It provides a numerical reference. Quality is scored once per target. The median uses warm calls with owned outputs from three passes.</p></footer>
<noscript>This offline viewer requires JavaScript.</noscript>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
"use strict";
const $=id=>document.getElementById(id), D=JSON.parse($("data").textContent);
const S=i=>D.strings[i], V=id=>$(id).value;
const labels={expanded:"Expanded · FP32",sdpa:"SDPA · FP32","expanded-bf16":"Expanded · BF16","sdpa-bf16":"SDPA · BF16",nc0:"Lossless",nc2048:"1/2048",nc512:"1/512",nc192:"1/192",nc64:"1/64",fp16:"Uniform FP16",bf16:"Uniform BF16",s8:"Uniform S8"};
const f=(n,d=2)=>Number(n).toLocaleString("en-US",{minimumFractionDigits:d,maximumFractionDigits:d});
const exp=n=>+n===0?"0":Number(n).toExponential(2);
const esc=x=>String(x).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
let arm="expanded",plan="nc512",focusNode="",mode="runtime";
function table(head,rows){
  return '<div class="card"><table><thead><tr>'+head.map(h=>'<th scope="col">'+h+'</th>').join("")+'</tr></thead><tbody>'+rows.map(([id,...cells])=>
    '<tr class="'+(id===(mode==="runtime"?arm:plan)?"active":"")+'">'+cells.map((v,i)=>'<td'+(i?' data-label="'+head[i]+'"':'')+'>'+v+'</td>').join("")+'</tr>'
    ).join("")+'</tbody></table></div>';
}
const button=id=>'<button data-arm="'+id+'" aria-pressed="'+(id===(mode==="runtime"?arm:plan))+'">'+labels[id]+'</button>';
function compile(g){
  const byName=new Map(),profile=new Map();
  function add(map,key,v){if(!map.has(key))map.set(key,[]);map.get(key).push(v)}
  g.events.forEach(([key,status,group,us,impl])=>add(profile,key,{status:S(status),roles:S(group),us,impl:S(impl)}));
  const nodes=g.nodes.map(([key,type,prec,layouts,impl,order,sources,parents,ports],i)=>{
    add(byName,key,i);
    return {i,key,name:S(key),type:S(type),prec:S(prec),layouts:S(layouts),impl:S(impl),order:S(order),
      sources:sources.map(S),parents,ports,next:[]};
  });
  const unmatched=[];
  for(const [key,events] of profile){
    const ids=byName.get(key)||[];
    if(ids.length!==1)for(const e of events)unmatched.push([S(key),e]);
  }
  for(const node of nodes){
    node.events=byName.get(node.key).length===1?profile.get(node.key)||[]:[];
    node.groups=[...new Set(node.events.flatMap(e=>e.roles.split("+")))];
    node.search=[node.name,node.type,node.prec,node.impl,...node.sources].join(" ").toLowerCase();
    node.parents.forEach((key,j)=>{
      const ids=byName.get(key)||[];
      if(ids.length===1)nodes[ids[0]].next.push([node.i,j]);
    });
  }
  return {nodes,byName,unmatched,events:g.events};
}
const graphs=Object.fromEntries(Object.entries(D.graphs).map(([k,g])=>[k,compile(g)]));
const graph=()=>graphs[arm+"-"+V("batch")];
const rows=()=>Object.keys(labels).filter(a=>(a in D.images)===(mode==="weights")).map(a=>
  D.rows.find(r=>r.arm===a&&r.panel===V("panel")&&r.batch===V("batch")));
function pickNode(){
  const g=graph(),node=g.nodes[Number(V("pick"))];
  if(!node||!V("pick")){$("chain").textContent="No matching node. Broaden the filters.";return}
  focusNode=node.name;
  function link(id,info){return '<button data-node="'+id+'">'+esc(g.nodes[id].name)+'<small>'+esc(info)+'</small></button>'}
  const before=node.parents.map((key,j)=>{
    const ids=g.byName.get(key)||[];
    if(ids.length!==1)return '<p>'+esc(S(key))+' · unresolved producer</p>';
    const parent=g.nodes[ids[0]],p=node.ports[j],descriptors=parent.layouts.split(",");
    const layout=(descriptors[p]||parent.layouts||"unknown").trim();
    return link(parent.i,"Input "+j+(p==null?"":" from port "+p)+" · "+layout);
  });
  const after=node.next.map(([id,j])=>link(id,"Consumer input "+j));
  const fields=[
    ["Type",node.type],["Precision",node.prec],["Outputs",node.layouts],["Primitive",node.impl],["Order",node.order],
    ["Sources",node.sources.join(", ")],["Groups",node.groups.join(", ")],
    ["Events",node.events.map(e=>e.status+(e.status==="EXECUTED"?" · "+e.us+" µs":"")+(e.impl?" · "+e.impl:"")).join(" / ")]
  ];
  $("chain").innerHTML='<div><div class="tag">Inputs · '+before.length+'</div>'+(before.join("")||"Graph source")+'</div>'+
    '<div class="node"><div class="tag">Runtime node '+node.i+'</div><h3>'+esc(node.name)+'</h3><dl>'+
    fields.map(([k,v])=>"<dt>"+k+"</dt><dd>"+esc(v||"Unreported")+"</dd>").join("")+"</dl></div>"+
    '<div><div class="tag">Consumer edges · '+after.length+'</div>'+(after.join("")||"No linked consumers")+'</div>';
}

function updateNodes(wanted=null){
  const g=graph(),q=V("search").trim().toLowerCase(),group=V("group"),status=V("status");
  const subset=g.nodes.filter(v=>v.search.includes(q)&&(!group||v.groups.includes(group))&&
    (!status||(status==="missing"?!v.events.length:v.events.some(e=>e.status===status))));
  $("count").textContent=subset.length+" of "+g.nodes.length+" runtime nodes match.";
  $("pick").replaceChildren(...subset.map(x=>new Option("#"+x.i+" · "+x.name+" · "+x.type+" · "+(x.prec||"unknown"),x.i)));
  const target=subset.find(x=>wanted===null?x.name===focusNode:x.i===wanted);
  if(target)$("pick").value=String(target.i);
  $("pick").disabled=!subset.length;
  pickNode();
}
function explore(data){
  $("compare").innerHTML=table(["Graph and hint","Source","Runtime","Executed","NOT_RUN","BF16 nodes","Reorders","Median ms"],
    data.map(r=>[r.arm,button(r.arm),r.source,r.runtime,r.executed,
      graphs[r.arm+"-"+V("batch")].events.filter(e=>S(e[1])==="NOT_RUN").length,
      r.bf16_nodes,r.reorders,f(r.p50_ms,3)]));
  $("selected").textContent=labels[arm]+" · batch "+V("batch");
  const g=graph();
  $("coverage").innerHTML="<p>"+g.events.length+" profiling events, "+g.unmatched.length+
      " without a unique runtime name match. "+g.nodes.filter(x=>!x.events.length).length+
      " nodes have no matched event. Microseconds refer to the plugin’s per-event real time in one profiled request. They cannot be added to recover wall time.</p>"+
    (g.unmatched.length?table(["Name","Event","Group"],g.unmatched.map(([k,v])=>["",esc(k),esc(v.status),esc(v.roles)])):"");
  updateNodes();
}
function storage(data){
  const base=Number(data[0].payload);
  const payload=r=>'<div class="bar"><div class="track"><i style="width:'+100*r.payload/base+'%"></i></div>'+f(r.payload/1048576)+'</div>';
  $("storage").innerHTML=table(["Plan","Payload MiB","Reduction","Restore ms","Median ms","Logit RMSE","Top 1 changes"],
    data.map(r=>[r.arm,button(r.arm),payload(r),f((1-r.payload/base)*100,1)+"%",f(r.restore_ms,3),f(r.p50_ms,3),exp(r.rmse),r.changed]));
  const image=D.images[plan],counts=Object.entries(image.counts).map(([format,k])=>k+" "+format.toUpperCase());
  $("bounds").innerHTML="<h3>"+labels[plan]+" · "+counts.join(" / ")+"</h3>"+
    (image.regions.length?
      '<p>Select a local boundary. The fraction used is the reconstruction bound divided by the allowed absolute perturbation.</p>'+
      '<label>Projection boundary<select id="region">'+image.regions.map(([cols],i)=>
        '<option value="'+i+'">'+esc(cols.map(([key])=>key).join(" × "))+'</option>').join("")+'</select></label><p id="cost"></p>':
      '<p>The uniform control chooses a single format for eligible images without optimizing a local error constraint.</p>');
  if(image.regions.length){
    function region(){
      const [cols,bound,tol]=image.regions[Number(V("region"))];
      const label=cols.map(([name,format])=>name+" · "+format.toUpperCase()).join(" and ");
      $("cost").textContent=label+". Bound "+exp(bound)+" ≤ "+exp(tol)+(tol>0?" · "+f(100*bound/tol,1)+"% of budget.":" · Exact reconstruction.");
    }
    $("region").onchange=region;
    region();
  }
}
function render(){
  const data=rows();
  $("ov").hidden=mode!=="runtime";
  $("nc").hidden=mode!=="weights";
  for(const k of ["runtime","weights"])$(k).setAttribute("aria-pressed",String(mode===k));
  $("context").textContent=f(data[0].tokens,0)+" scored targets · "+(24/V("batch"))+" batches per pass · Three warm passes";
  if(mode==="runtime")explore(data);else storage(data);
  $("accuracy").innerHTML=table(["Variant","Correct","Top 1 changes","Stable by margin","Nats / token","Δ nats","Logit RMSE","Max |Δ|"],
    data.map(r=>[r.arm,labels[r.arm],f(r.correct,0),f(r.changed,0),f(r.stable_margin,0),f(r.nll,5),exp(r.delta_ce),exp(r.rmse),exp(r.max_abs)]));
}
for(const k of ["batch","panel"])$(k).onchange=render;
for(const k of ["group","status"])$(k).onchange=()=>updateNodes();
$("search").oninput=()=>updateNodes();
$("pick").onchange=pickNode;
$("chain").onclick=e=>{
  const target=e.target.closest("button[data-node]");
  if(!target)return;
  for(const k of ["search","group","status"])$(k).value="";
  updateNodes(+target.dataset.node);
  $("pick").focus({preventScroll:true});
};
for(const k of ["runtime","weights"])$(k).onclick=()=>{mode=k;render()};
for(const k of ["compare","storage"])$(k).onclick=e=>{
  const target=e.target.closest("button[data-arm]");
  if(!target)return;
  if(mode==="runtime")arm=target.dataset.arm;else plan=target.dataset.arm;
  render();
  $(k).querySelector('[aria-pressed="true"]').focus({preventScroll:true});
};
render();
</script></body></html>
"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    options = ap.parse_args()
    target = HERE / "graph.html"
    contents = build()
    if options.check:
        if target.read_bytes() != contents:
            raise SystemExit("graph viewer changed")
    else:
        target.write_bytes(contents)
