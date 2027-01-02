"""Rebuild the offline weak-signal comparison from the audited CSV panels."""

import csv
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent


def table(name):
    with (HERE / name).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def build():
    data = dict(scores=table("signals/scores.csv"), costs=table("signals/decisions.csv"))
    if len(data["scores"]) != 60 or len(data["costs"]) != 4:
        raise ValueError("incomplete recovery panel")
    return PAGE.replace(
        "__PANEL__", json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    )


PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Late training corrections · BCIR Intel Phase 4</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#122e35;background:#f5f5ee;font:16px/1.46 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1110px;margin:auto;padding:clamp(16px,4vw,48px)}h1{font-size:clamp(33px,5vw,56px);letter-spacing:-.05em;line-height:1.08;margin:14px 0}
h2{font-size:1.28rem;margin:0 0 8px;letter-spacing:-.025em}p{max-width:83ch;color:#435960;margin:8px 0}b,strong{color:#14353c}
.kicker{font:700 .8rem ui-monospace,monospace;color:#00685f;letter-spacing:.07em}section{background:#fff;border:1px solid #d5e2dd;border-radius:15px;padding:clamp(14px,2.6vw,28px);margin:22px 0}
.controls{display:flex;gap:16px;flex-wrap:wrap;align-items:end}label{display:grid;gap:6px;font-weight:600;font-size:14px}
select,button,input{font:inherit;max-width:100%;min-height:34px;accent-color:#00796a}button,select{background:#edf4f2;color:#053c37;border:1px solid #b1cbc4;padding:7px 13px;border-radius:6px;cursor:pointer}
button:hover{background:#deeeea}.line{display:grid;grid-template-columns:138px 1fr 186px;gap:12px;align-items:center;margin:17px 0;font-size:14px}
.rail{position:relative;height:31px;background:linear-gradient(90deg,#e7f4ef 50%,#fbf2e8 50%);border-radius:5px}
.rail:before{content:"";position:absolute;left:50%;height:100%;border-left:1px solid #476770}
.ci,.dot{background:var(--c);position:absolute;top:50%;transform:translateY(-50%);height:4px}.dot{width:12px;height:12px;transform:translate(-50%,-50%);border-radius:50%;box-shadow:0 0 0 2px white}
.darker{color:#093f39;font-weight:620}.note{font-size:14px}.wide{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px;text-align:right}
td,th{padding:11px 9px;border-bottom:1px solid #e1e8e5;white-space:nowrap}td:first-child,th:first-child{text-align:left;padding-left:0}th{color:#36555b}
#decision{border-left:4px solid #006c62;padding:10px 16px;background:#edf6f3;margin-top:14px}
@media(max-width:680px){.line{grid-template-columns:1fr;gap:4px}.line span:last-child{text-align:right}section{margin:15px 0}}
</style>
<main><div class="kicker">BCIR &nbsp; / &nbsp; INTEL 04 &nbsp; / &nbsp; TRAINING</div>
<h1>When is a small update worth keeping?</h1>
<p>Three B0 training seeds share their first 90 Q8.8 updates with four continuations. Only the final 30 updates change. Compare the loss on fixed held-out text, then price the extra state.</p>
<section><h2>Change from continued Q8.8</h2>
<div class="controls">
<label>Prior target occurrences<select id="band"><option value="1-8">Rare · 1–8</option><option value="absent">Unseen · 0</option><option value="9-128">9–128</option><option value="129+">129+</option><option value="all">All targets</option></select></label>
<label>Evaluation step<select id="step"><option>120</option><option>105</option><option>90</option></select></label></div>
<p class="note" id="baseline"></p><div id="chart"></div><p class="note" id="legend"></p>
<div class="wide"><table><thead><tr><th>Continuation</th><th>CE, nats</th><th>Top-1</th><th>Improved seeds</th><th>Median ms/step</th><th>Carry, MiB</th><th>Traffic, MiB/step</th></tr></thead><tbody id="rows"></tbody></table></div>
<p class="note">Token counts use only the prefix. An ID can be a byte fragment. The same 49,152 positions occur at each seed. Timings cover complete updates 91–120. Maximum logical carry traffic includes a read and a write, excluding indices. Actual DRAM traffic depends on caching.</p></section>
<section><h2>Explore the step-120 decision</h2><p>Require rare-target improvement in all three seeds and a negative upper paired 95% limit. Adjust the two practical tolerances below. Exploratory choices leave the recorded decision unchanged.</p>
<div class="controls"><label>Minimum rare gain <output id="rg"></output><input type="range" id="gain" min="0" max="100" value="10" step="1"></label>
<label>Allowed overall CE increase <output id="og"></output><input type="range" id="allow" min="0" max="50" value="2" step="1"></label>
<button id="reset">Restore protocol</button></div><div id="decision" aria-live="polite"></div>
<div class="wide"><table><thead><tr><th>Continuation</th><th>Rare change</th><th>Upper 95%</th><th>All targets</th><th>Recorded</th><th>Explored</th></tr></thead><tbody id="gates"></tbody></table></div>
<p class="note">A pass justifies further testing. Three seeds give limited precision. Residuals carry pre-clipping differences. Returning to FP32 does not restore information lost before step 91. These are stress tests of fixed-point gradients.</p></section>
<p class="note">Source files in the Phase 4 archive include signals/PROTOCOL.md, signals/scores.csv and signals/decisions.csv. This page reads no external data.</p></main>
<script>
const data=__PANEL__, names={plain:"Q8.8",rare:"Rare rows",full:"Full feedback",fp32:"Return to FP32"};
const id=s=>document.getElementById(s), fmt=(x,d=4)=>(+x).toFixed(d), sign=x=>(+x>0?"+":"")+fmt(x);
const score=(a,s,b)=>data.scores.find(v=>v.arm===a&&v.step==s&&v.band===b);
function draw(){
 const b=id("band").value,s=id("step").value, base=score("plain",s,b),ci=s==="120"&&["1-8","all"].includes(b);
 id("baseline").textContent=fmt(base.exposures,0)+" target observations across seeds. Negative changes on the left mean lower cross-entropy.";
 const pts=data.costs.map(v=>score(v.arm,s,b));
 const edge=1.12*Math.max(.001,...pts.flatMap(v=>(ci?[v.low,v.high,v.delta_nats]:[v.delta_nats]).map(Math.abs)));
 const loc=x=>50+50*x/edge;
 id("chart").innerHTML=pts.slice(1).map(v=>{
 const bar=ci?'<i class="ci" style="left:'+loc(v.low)+'%;width:'+(loc(v.high)-loc(v.low))+'%"></i>':"";
 const label=ci?' ['+fmt(v.low,3)+', '+fmt(v.high,3)+']':'';
 return '<div class="line"><strong>'+names[v.arm]+'</strong><div class="rail" style="--c:'+(+v.delta_nats<=0?'#00695d':'#b04b19')+'">'+bar+'<i class="dot" style="left:'+loc(v.delta_nats)+'%"></i></div><span>'+sign(v.delta_nats)+label+'</span></div>'}).join("");
 id("legend").textContent="Scale ±"+fmt(edge)+" nats. "+(ci?"Bars show 95% paired bootstrap intervals over seeds and windows.":"Intervals are available at step 120 for rare and all targets.");
 id("rows").innerHTML=data.costs.map((v,i)=>'<tr><td>'+names[v.arm]+'</td><td>'+fmt(pts[i].nats)+'</td><td>'+fmt(100*pts[i].accuracy,3)+'%</td><td>'+(i?pts[i].seed_wins+'/3':'—')+'</td><td>'+fmt(v.step_ms,2)+'</td><td>'+fmt(v.carry_max/1048576,3)+'</td><td>'+fmt(v.max_residual_traffic/1048576,3)+'</td></tr>').join("");
}
function gate(){
 const g=id("gain").value/1000,h=id("allow").value/1000;
 id("rg").textContent=fmt(g,3)+" nats";id("og").textContent=fmt(h,3)+" nats";
 let yes=[];
 id("gates").innerHTML=data.costs.slice(1).map(v=>{
 const r=score(v.arm,120,"1-8"),a=score(v.arm,120,"all");
 const ok=+r.delta_nats<=-g&&+r.seed_wins===3&&+r.high<0&&+a.delta_nats<=h;
 if(ok)yes.push(names[v.arm]);
 return '<tr><td>'+names[v.arm]+'</td><td>'+sign(r.delta_nats)+'</td><td>'+sign(r.high)+'</td><td>'+sign(a.delta_nats)+'</td><td>'+(+v.qualifies?'Pass':'Fail')+'</td><td class="darker">'+(ok?'Pass':'Fail')+'</td></tr>'}).join("");
 id("decision").textContent=yes.length?yes.join(", ")+(yes.length===1?" meets":" meet")+" these criteria.":"No tested continuation meets these criteria.";
}
id("reset").onclick=()=>{id("gain").value=10;id("allow").value=2;gate()};
for(const k of ["step","band"])id(k).onchange=draw;
for(const k of ["gain","allow"])id(k).oninput=gate;
draw();gate();
</script></html>
"""

if __name__ == "__main__":
    path = HERE / "weak.html"
    content = build()
    if "--check" in sys.argv:
        if path.read_bytes() != content.encode("utf-8"):
            raise ValueError("stale weak-signal page")
    else:
        path.write_bytes(content.encode("utf-8"))
