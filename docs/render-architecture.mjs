// Deterministic static rendering of the architecture graph; no external dependencies.
import { readFileSync, writeFileSync } from 'node:fs';
function render(source){
 const nodes={},edges=[];
 for(const line of source.trim().split("\n").slice(1)){
 const m=line.trim().match(/^([A-Z])(?:\[([^\]]+)\]|\{([^}]+)\})?\s*-->(?:\|([^|]+)\|)?\s*([A-Z])(?:\[([^\]]+)\]|\{([^}]+)\})?$/);
 if(!m)throw Error("Unsupported Mermaid line: "+line);
 const [,a,al,ad,l,b,bl,bd]=m;
 if(al||ad)nodes[a]={label:al||ad,decision:!!ad};
 if(bl||bd)nodes[b]={label:bl||bd,decision:!!bd};
 edges.push([a,b,l||""]);
 }
 const pos={U:[560,55],G:[560,145],M:[560,280],S:[560,400],A:[560,530],D:[155,145],C:[155,280],B:[155,400],K:[155,530],L:[155,665],O:[965,280],R:[965,665],F:[965,790],J:[965,915],T:[965,1040],E:[560,790],P:[560,915]};
 const routes={
 "U-G":["M560 79 V121"],"G-M":["M485 169 V256",475,211],"M-S":["M560 304 V376"],"S-A":["M560 424 V506"],
 "A-L":["M430 530 H350 V665 H285",350,595],"L-A":["M285 649 H320 V550 H430"],
 "D-C":["M155 169 V256"],"C-B":["M155 304 V376"],"B-K":["M155 424 V506"],"K-L":["M155 554 V641",155,598],
 "A-R":["M690 530 H965 V641"],"R-F":["M965 689 V766"],"R-J":["M1095 665 H1120 V915 H1095"],"J-T":["M965 939 V1016"],"T-E":["M835 1040 H720 V790 H690"],
 "A-E":["M560 554 V754"],"E-A":["M430 790 H400 V570 H530 V554",400,725],"E-P":["M560 826 V891",560,860],"P-M":["M430 915 H310 V280 H430"],"O-S":["M965 304 V400 H690",835,365]};
 const esc=s=>s.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
 const wrap=(s,max)=>{const out=[];let row="";for(const w of s.split(" ")){if(row&&(row+" "+w).length>max){out.push(row);row=w}else row+=(row?" ":"")+w;}if(row)out.push(row);return out};
 const label=(s,x,y,cls)=>{const ls=wrap(s,cls==="edge"?25:30);return `<text x="${x}" y="${y-(ls.length-1)*8}" class="${cls}" text-anchor="middle">${ls.map((v,i)=>`<tspan x="${x}" dy="${i?16:0}">${esc(v)}</tspan>`).join("")}</text>`};
 if(!source.startsWith("flowchart TD\n")||Object.keys(nodes).length!==Object.keys(pos).length||new Set(edges.map(([a,b])=>a+"-"+b)).size!==Object.keys(routes).length||edges.length!==21)throw Error("Update diagram layout for changed graph");
 const out=['<svg xmlns="http://www.w3.org/2000/svg" width="1140" height="1090" viewBox="0 0 1140 1090" role="img" aria-labelledby="title desc">','<title id="title">WSL Dev Harness architecture</title>','<desc id="desc">GPT supervisor, native Codex, restricted local inference, independent acceptance, hash-bound review and cleanup.</desc>','<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0 L8 4 L0 8 Z" fill="#64748b"/></marker></defs>','<style>.node{font:600 15px system-ui,sans-serif;fill:#172b4d}.edge{font:12px system-ui,sans-serif;fill:#334155;paint-order:stroke;stroke:#f8fafc;stroke-width:5px;stroke-linejoin:round}.path{fill:none;stroke:#64748b;stroke-width:1.7;marker-end:url(#arrow)}</style>','<rect width="1140" height="1090" rx="14" fill="#f8fafc"/>'];
 for(const [a,b,l] of edges){
 const duplicate=a==="G"&&b==="M"&&l.startsWith("Reviewed");
 const [d,x,y]=duplicate?["M650 169 V256",655,211]:routes[a+"-"+b]||[];
 if(!d||!nodes[a]||!nodes[b]||(l&&x===undefined))throw Error("Missing route "+a+"-"+b);
 out.push(`<path class="path" d="${d}"/>`);if(l)out.push(label(l,x,y,"edge"));
 }
 for(const [id,n] of Object.entries(nodes)){
 const [x,y]=pos[id]||[];if(x===undefined)throw Error("Missing node "+id);
 const fill=id==="A"||id==="G"?"#dbeafe":n.decision?"#fef3c7":"#ffffff";
 const shape=n.decision?`<polygon points="${x},${y-36} ${x+130},${y} ${x},${y+36} ${x-130},${y}" fill="${fill}" stroke="#94a3b8" stroke-width="1.4"/>`:`<rect x="${x-130}" y="${y-24}" width="260" height="48" rx="9" fill="${fill}" stroke="#94a3b8" stroke-width="1.4"/>`;
 out.push(`<g id="node-${id}">${shape}${label(n.label,x,y+5,"node")}</g>`);
 }
 return out.join("\n")+"\n</svg>\n";
}
const source = readFileSync(new URL('./architecture.mmd', import.meta.url), 'utf8');
const target = new URL('./architecture.svg', import.meta.url);
const svg = render(source);
if (process.argv.includes('--check')) {
  if (readFileSync(target, 'utf8') !== svg) throw Error('Architecture SVG is stale; run node docs/render-architecture.mjs');
} else writeFileSync(target, svg);
