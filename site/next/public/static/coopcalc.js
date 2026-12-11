(()=>{"use strict";const Ge=["upgrade","talent","item","mastery","topbar","sector"],je={upgrade:"Unit Upgrades",talent:"Commander Talents & Buffs",item:"General Arsenal Slot",mastery:"Planet Mastery Slot",topbar:"Topbar Powers",sector:"System Masteries (Galactic War)"},Xe={upgrade:"Upgrades",talent:"Talents",item:"Arsenal",mastery:"Planet Mastery",topbar:"Topbar",sector:"System Masteries"},Ve="Lv 1–4 stack per system · Lv 5 at max",es="https://arrivalofthereplays.com",ss=[{id:"base",label:"Base (Lv1)",title:"Clear all modifiers to base Lv1 stats"},{id:"upgrades",label:"Unit Upgrades Only",title:"Enable non-conflicting unit upgrades & commander talents (no masteries or items)"},{id:"masteries",label:"Full Masteries Only",title:"Enable all applicable Planet & System Masteries (no unit upgrades)"},{id:"endgame",label:"Max Endgame",title:"Enable all applicable upgrades, items, powers, and masteries"}],qe={hp:"Health",shields:"Shields",armor:"Armor",hpRegen:"HP Regen/s",shieldRegen:"Shield Regen/s",energy:"Max Energy",energyRegen:"Energy Regen",speed:"Move Speed",sight:"Vision Range",dmg:"Weapon Damage",period:"Attack Period",atkSpd:"Attack Speed",range:"Attack Range",splash:"Splash Radius",pierce:"Armor Pierce",dr:"Damage Reduction",splashDr:"Splash Resist",lifesteal:"Lifesteal",healMult:"Healing Received",cdr:"Ability CDR",costHex:"Hexite Cost",costFlux:"Flux Cost"};function o(d){return String(d??"").replace(/[&<>"']/g,y=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[y])}function i(d,y=2){if(d==null||Number.isNaN(Number(d)))return"—";const r=Number(d);return Math.abs(r-Math.round(r))<1e-6?String(Math.round(r)):r.toFixed(y).replace(/\.?0+$/,"")}function ee(d,y,r,u){if(d.cmd&&d.cmd!==y||!r||!Array.isArray(d.targets)||Array.isArray(d.exclude)&&d.exclude.some(h=>r.match.includes(h)))return!1;if(d.targets.some(h=>r.match.includes(h)))return!0;if(d.conditionalTargets&&u){const h=d.conditionalTargets[r.key];if(h&&u[h])return!0}return!1}function ts(d,y,r){const u=d.perUnit&&y&&d.perUnit[y.key]?d.perUnit[y.key]:d.effects||[],h=Math.max(0,(r||1)-1);return u.map(s=>{const f=Array.isArray(s.vals)?s.vals[Math.min(h,s.vals.length-1)]:s.val;return typeof f=="string"?{stat:s.stat,op:s.op,val:f,vs:s.vs}:{stat:s.stat,op:s.op,val:Number(f??0),vs:s.vs}}).filter(s=>typeof s.val=="string"||s.op==="set"||Math.abs(s.val)>1e-9)}function Ne(d,y,r){let u=d.desc||"";if(Array.isArray(d.lvDescs)&&d.lvDescs.length){const h=Math.max(0,Math.min(d.lvDescs.length-1,(y||1)-1));u=d.lvDescs[h]}return r&&d.unitDescNotes&&d.unitDescNotes[r.key]&&(u=`${u} (${d.unitDescNotes[r.key]})`),u}function as(d,y){if(Array.isArray(d.lvSpecials)&&d.lvSpecials.length){const r=Math.max(0,Math.min(d.lvSpecials.length-1,(y||1)-1));return d.lvSpecials[r]}return d.special||null}function cs(d,y){if(Array.isArray(d.lvBonuses)&&d.lvBonuses.length){const r=Math.max(0,Math.min(d.lvBonuses.length-1,(y||1)-1));return d.lvBonuses[r]}return null}function We(d){return!d||!d.tierLabel?"":`<span class="cc-pill ${d.tier==="lv5"?"tier-m5":d.tier==="xol"?"tier-xol":"tier-rep"}">${o(d.tierLabel)}</span>`}function ns(d){return!d||!d.badge?"":`<span class="cc-pill ${d.badge==="Active"?"badge-active":d.badge==="Aura"?"badge-aura":"badge-cond"}">${o(d.badge)}</span>`}function _e(d,y,r){const u=()=>{if(!y)return;clearTimeout(y._ccCopyTimer);const s=y.querySelector("[data-btn-lbl]")||y;s.textContent="Copied!",y.classList.add("copied"),y._ccCopyTimer=setTimeout(()=>{s.textContent=r,y.classList.remove("copied")},1600)},h=()=>{try{const s=document.createElement("textarea");s.value=d,s.setAttribute("readonly",""),s.style.cssText="position:fixed;top:-9999px;left:-9999px;opacity:0",document.body.appendChild(s),s.select(),document.execCommand("copy"),s.remove(),u()}catch{}};navigator.clipboard&&typeof navigator.clipboard.writeText=="function"?navigator.clipboard.writeText(d).then(u).catch(h):h()}function os(d,y,r,u){if(!d||!Array.isArray(d.modifiers)||!y||!r||!u)return"";const h=[];for(let s=0;s<d.modifiers.length;s++){const f=d.modifiers[s],C=Number(y[f.id]||0);if(C<=0||!ee(f,r.id,u,y))continue;const A=Math.max(1,Math.min(f.maxLv||1,Math.round(C)));h.push(A===1?String(s):`${s}-${A}`)}return h.join(".")}function is(d,y,r,u){const h={};if(!y||!d||!Array.isArray(d.modifiers)||!r||!u)return h;const s=new Map(d.modifiers.map($=>[$.id,$])),f=String(y).split(/[,.]/).slice(0,200),C=new Set,A=[];for(const $ of f){const w=$.trim();if(!w)continue;let P=w,E=1;const K=w.match(/^(\d+)(?:[:-](\d+))?$/);if(K)P=K[1],E=K[2]!==void 0?Number(K[2]):1;else{const q=w.indexOf(":");q>=0&&(P=w.slice(0,q).trim(),E=Number(w.slice(q+1).trim()))}if(!P||!Number.isFinite(E)||E<=0)continue;let j=null;if(/^\d+$/.test(P)){const q=Number(P);q>=0&&q<d.modifiers.length&&(j=d.modifiers[q])}else j=s.get(P)||null;if(!j||j.cmd&&j.cmd!==r.id)continue;const N=Math.max(1,Number(j.maxLv||1)),z=Math.max(1,Math.min(N,Math.round(E)));A.push({mod:j,lv:z})}for(let $=0;$<2;$++)for(const{mod:w,lv:P}of A)if(!h[w.id]&&ee(w,r.id,u,h)){if(w.group){if(C.has(w.group))continue;C.add(w.group)}h[w.id]=P}return h}function ze(d,y,r,u){const h=new URLSearchParams;y&&y.id&&h.set("cmd",y.id),r&&r.key&&h.set("unit",r.key);const s=os(d,u,y,r);return s&&h.set("m",s),h}function Ze(d,y,r,u){const h=ze(d,y,r,u).toString();return`${es}/coop-calculator${h?"?"+h:""}`}function Qe(d,y,r,u){const h=ze(d,y,r,u).toString();try{const s=location.pathname.replace(/\/+$/,"").toLowerCase();if((s==="/coop-calculator"||s==="/coop-calc")&&!location.hash)history.replaceState(history.state,"","/coop-calculator"+(h?"?"+h:""));else{const f=location.pathname==="/"?"/":location.pathname;history.replaceState(history.state,"",f+"#coop-calc"+(h?"?"+h:""))}}catch{}}function ls(d,y,r,u,h){const{base:s,out:f}=u,C=r.weapon,A=[];if(C&&f.dps>0){const E=f.weaponTargets==="Heal"?"HPS":"DPS",K=s.dps>0?(f.dps-s.dps)/s.dps*100:0,j=Math.abs(K)>=.5?` (${K>0?"+":""}${i(K,0)}%)`:"";let N=`${i(f.dps,1)} ${E}${j}`;if(f.secondary&&f.secondary.dps>0){const z=f.secondary.targets==="Air"?"AA DPS":"sec DPS";N+=` + ${i(f.secondary.dps,1)} ${z}`}A.push(N)}else r.role&&A.push(r.role);const $=f.baseEhp>0?(f.ehp-f.baseEhp)/f.baseEhp*100:0,w=Math.abs($)>=.5?` (${$>0?"+":""}${i($,0)}%)`:"";A.push(`${i(f.ehp,0)} EHP${w}`),C&&f.range>0?A.push(`${i(f.range,1)} range`):f.speed>0&&A.push(`${i(f.speed,1)} speed`);const P=Ze(d,y,r,h);return`${r.name} (${y.name}): ${A.join(", ")} — ${P}`}function Fe(d,y,r,u,h){if(d==="base")return{};const s={},f=A=>d==="upgrades"?A.cat==="upgrade"||A.cat==="talent":d==="masteries"?A.cat==="mastery"||A.cat==="sector":!0,C=new Set;for(const A of y.modifiers)f(A)&&r[A.id]&&A.group&&ee(A,u.id,h,r)&&(C.has(A.group)||(C.add(A.group),s[A.id]=A.cat==="sector"?A.defaultLv||1:A.maxLv||1));for(let A=0;A<2;A++)for(const $ of y.modifiers)if(f($)&&!s[$.id]&&ee($,u.id,h,s)){if($.group){if(C.has($.group))continue;C.add($.group)}s[$.id]=$.cat==="sector"?$.defaultLv||1:$.maxLv||1}return s}function Ye(d,y,r,u){const h={},s=new Set;for(const $ of d.modifiers)$.cat==="sector"&&s.add($.id);for(const[$,w]of Object.entries(y||{}))!s.has($)&&w>0&&(h[$]=w);const f=_(d,h,r,u).out,C=Array.isArray(u.match)&&u.match.includes("hero"),A=[];for(const $ of d.modifiers){if($.cat!=="sector"||!$.effects||!$.effects.length||!ee($,r.id,u,h))continue;const w=Math.max(1,Number($.maxLv||5)),P=_(d,{...h,[$.id]:w},r,u).out,E=u.weapon&&f.dps>0?(P.dps-f.dps)/f.dps*100:0,K=f.secondary&&P.secondary&&f.secondary.dps>0?(P.secondary.dps-f.secondary.dps)/f.secondary.dps*100:0,j=f.ehp>0?(P.ehp-f.ehp)/f.ehp*100:0,N=u.weapon?P.range-f.range:0,z=f.energy>0?(P.energy-f.energy)/f.energy*100:0,q=f.energy>0?P.energyRegenPct-f.energyRegenPct:0,X=P.cdr-f.cdr,Y=P.hpRegen-f.hpRegen,oe=f.shields>0?P.shieldRegen-f.shieldRegen:0,t=Y+oe,se=u.weapon?P.pierce-f.pierce:0,J=P.splashDr-f.splashDr,ie=P.sight-f.sight,F=[];if(Math.abs(E)>=.5){const ve=u.weapon.targets==="Heal"?"HPS":"DPS";F.push(`+${i(E,0)}% ${ve}`)}else Math.abs(K)>=.5&&F.push(`+${i(K,0)}% Sec DPS`);if(Math.abs(j)>=.5&&F.push(`+${i(j,0)}% EHP`),N>=.05&&F.push(`+${i(N,1)} Range`),z>=.5?F.push(`+${i(z,0)}% Energy`):q>=.5&&F.push(`+${i(q,0)}% Energy Regen`),X>=.5&&F.push(`-${i(X,1)}% CDR`),se>=.1&&F.push(`+${i(se,1)} Pierce`),J>=.5&&F.push(`+${i(J,0)}% AoE Res`),Y>=.05&&F.push(`+${i(Y,2)} HP/s${oe>=.05?" & Sh/s":""}`),ie>=.5&&!F.length&&F.push(`+${i(ie,0)} Vision`),!F.length)continue;const W=Math.max(E,K*.7),T=N>0?N*16+(f.range>0?Math.min(20,N/f.range*100*.35):0):0,I=f.energy>0||C?.95:.45,le=f.ehp>0?Math.min(35,t*10/f.ehp*100*1.1):0,ge=W*1.45+j*1.15+T+se*11+(z>0?z*.28+q*.06:0)+X*I+le+J*.7+ie*.6;ge<=0||A.push({mod:$,evalLv:w,score:ge,impacts:F})}return A.sort(($,w)=>w.score-$.score),A.slice(0,5)}function rs(d,y,r={}){const{suffix:u="",dp:h=1,lowerIsBetter:s=!1,zeroLabel:f=null}=r,C=y-d,A=Math.abs(d)>1e-6,$=Math.abs(y)>1e-6;if(!A&&!$)return{cls:"flat",text:f||"—"};if(Math.abs(C)<.005||i(d,h)===i(y,h))return{cls:"flat",text:"0%"};const P=(s?C<0:C>0)?"good":"bad",K=`${C>0?"+":"−"}${i(Math.abs(C),h)}${u}`;if(A){const j=C/d*100,N=j>0?"+":"−";return{cls:P,text:`${K} (${N}${i(Math.abs(j),1)}%)`}}return{cls:P,text:K}}function _(d,y,r,u){const h={hp:Number(u.hp||0),shields:Number(u.shields||0),armor:Number(u.armor||0),hpRegen:Number(u.hpRegen||0),shieldRegen:Number(u.shieldRegen||0),energy:Number(u.energy||0),energyRegenAdd:0,energyRegenPct:0,speed:Number(u.speed||0),sight:Number(u.sight||0),costHex:Number(u.cost&&u.cost.hexite||0),costFlux:Number(u.cost&&u.cost.flux||0),dmg:u.weapon?Number(u.weapon.damage||0):0,burst:u.weapon?Number(u.weapon.burst||1):1,period:u.weapon?Number(u.weapon.period||0):0,dps:u.weapon?Number(u.weapon.dps||0):0,range:u.weapon?Number(u.weapon.range||0):0,splash:u.weapon?Number(u.weapon.splash||0):0,pierce:u.weapon?Number(u.weapon.pierce||0):0,dr:0,splashDr:0,lifesteal:0,healMult:0,cdr:0},s={hp:{basePct:[],add:[],pct:[]},shields:{basePct:[],add:[],pct:[]},armor:{add:[],pct:[]},hpRegen:{add:[],pct:[]},shieldRegen:{min:[],add:[],pct:[]},energy:{basePct:[],set:[],add:[],pct:[]},energyRegen:{add:[],pct:[]},speed:{add:[],pct:[]},sight:{add:[]},dmg:{set:[],add:[],pct:[]},burst:{set:[]},period:{set:[]},atkSpd:{pct:[]},range:{add:[]},splash:{set:[],add:[]},pierce:{set:[],add:[]},targets:{set:[]},bonusVs:{set:[]},dr:{add:[]},splashDr:{add:[]},lifesteal:{add:[]},healMult:{pct:[]},cdr:{cdrPct:[],cdHaste:[],add:[]},costHex:{add:[],subPct:[]},costFlux:{add:[],subPct:[]}},f=[],C=[],A=[];for(const e of d.modifiers){const n=y[e.id];if(!n||!ee(e,r.id,u,y))continue;A.push({mod:e,lv:n});const v=e.cat==="sector"?`×${n}`:`${e.lvLabel||"Lv"} ${n}`,a=e.maxLv>1?`${e.name} (${v})`:e.name,m=ts(e,u,n);for(const S of m){const M=s[S.stat];!M||!M[S.op]||M[S.op].push({val:S.val,vs:S.vs,src:a})}if(e.armyBonus){const S=cs(e,n)||Ne(e,n,u);C.push({name:e.name,lvTxt:e.maxLv>1?v:"",text:S,slot:je[e.cat]||e.cat,icon:e.icon})}const x=as(e,n);x&&f.push({text:x,src:a})}const $=[];function w(e){return e<0?`−${i(Math.abs(e))}`:`+${i(e)}`}function P(e,n="%"){return e.map((v,a)=>{const m=`${i(Math.abs(v.val))}${n} [${o(v.src)}]`;return a===0?v.val<0?`−${m}`:m:v.val<0?`− ${m}`:`+ ${m}`}).join(" ")}function E(e,n,v=""){const a=s[e],m=a.set||[];if(m.length){const O=m[m.length-1];return $.push(`${qe[e]}: set to <b>${i(O.val)}${v}</b> [${o(O.src)}]`),O.val}const x=a.basePct||[],S=x.reduce((O,R)=>O+R.val,0),M=a.add.reduce((O,R)=>O+R.val,0),H=a.pct.reduce((O,R)=>O+R.val,0),G=(n*(1+S/100)+M)*(1+H/100);if((x.length||a.add.length||a.pct.length)&&(Math.abs(G-n)>1e-4||a.add.length)){let O=`${i(n)} base`;if(x.length){const B=P(x);O=`(${O} × (1 + ${i(S)}% base boost from ${B}))`}const R=[O];a.add.forEach(B=>R.push(`${w(B.val)} [${o(B.src)}]`));let L=R.join(" ");if(a.pct.length){const B=P(a.pct);L=`${x.length&&!a.add.length?L:`(${L})`} × (1 + ${i(H)}% from ${B})`}const me=x.length&&a.pct.length?'<span class="cc-formula-note">Base boost multiplies with % buffs</span>':a.pct.length>1?'<span class="cc-formula-note">% buffs add together</span>':"";$.push(`${qe[e]}: ${L} = <b>${i(G)}${v}</b>${me}`)}return G}const K=E("hp",h.hp),j=E("shields",h.shields),N=E("armor",h.armor),z=E("energy",h.energy),q=E("speed",h.speed),X=s.healMult.pct.reduce((e,n)=>e+n.val,0),Y=1+X/100;s.healMult.pct.length&&$.push(`Healing Received: 1 + ${s.healMult.pct.map(e=>`${i(e.val)}% [${o(e.src)}]`).join(" + ")} = <b>×${i(Y)}</b><span class="cc-formula-note">scales HP Regen &amp; Lifesteal</span>`);const oe=s.hpRegen.add.reduce((e,n)=>e+n.val,0),t=s.hpRegen.pct.reduce((e,n)=>e+n.val,0),se=(h.hpRegen+oe)*(1+t/100)*Y;if(s.hpRegen.add.length||(s.hpRegen.pct.length||s.healMult.pct.length)&&h.hpRegen+oe>0){const e=[`${i(h.hpRegen)} base`];s.hpRegen.add.forEach(v=>e.push(`${w(v.val)} [${o(v.src)}]`));let n=e.join(" ");if(s.hpRegen.pct.length){const v=P(s.hpRegen.pct);n=`(${n}) × (1 + ${i(t)}% from ${v})`}X>0&&(n=`(${n}) × ${i(Y)} [Healing Received]`),$.push(`HP Regen/s: ${n} = <b>${i(se)}/s</b><span class="cc-formula-note">${i(se*3)} HP every 3.0s tick</span>`)}let J=0;const ie=0;if(j>0){const e=s.shieldRegen.min.reduce((x,S)=>!x||S.val>x.val?S:x,null),n=e&&e.val>h.shieldRegen?e.val:h.shieldRegen,v=s.shieldRegen.add.reduce((x,S)=>x+S.val,0),a=s.shieldRegen.pct.reduce((x,S)=>x+S.val,0);J=(n+v)*(1+a/100);const m=!!(e&&e.val>h.shieldRegen);if(m||s.shieldRegen.add.length||s.shieldRegen.pct.length&&n+v>0){const S=[m?`${i(n)} innate min [${o(e.src)}]`:`${i(h.shieldRegen)} base`];s.shieldRegen.add.forEach(H=>S.push(`${w(H.val)} [${o(H.src)}]`));let M=S.join(" ");if(s.shieldRegen.pct.length){const H=P(s.shieldRegen.pct);M=`(${M}) × (1 + ${i(a)}% from ${H})`}$.push(`Shield Regen/s: ${M} = <b>${i(J)}/s</b><span class="cc-formula-note">${i(J*3)} per 3.0s tick (out of combat)</span>`)}}let F=0,W=0;if(z>0){if(F=s.energyRegen.add.reduce((e,n)=>e+n.val,0),W=s.energyRegen.pct.reduce((e,n)=>e+n.val,0),s.energyRegen.add.length){const e=F*(1+W/100),n=s.energyRegen.add.map(a=>`${w(a.val)}/s [${o(a.src)}]`).join(" "),v=W>0?` × (1 + ${i(W)}%) = <b>+${i(e)}/s</b>`:` = <b>+${i(F)}/s</b>`;$.push(`Energy Regen (Flat): ${n}${v}`)}s.energyRegen.pct.length&&$.push(`Energy Regen: +${i(W)}% (${P(s.energyRegen.pct)})`)}const T=s.costHex.add.reduce((e,n)=>e+n.val,0),I=s.costHex.subPct.reduce((e,n)=>e+n.val,0),le=Math.max(0,(h.costHex+T)*(1-I/100));if((s.costHex.add.length||s.costHex.subPct.length)&&h.costHex>0){let e=`${i(h.costHex)}`;s.costHex.add.length&&(e=`(${e} ${s.costHex.add.map(n=>`${w(n.val)} [${o(n.src)}]`).join(" ")})`),s.costHex.subPct.length&&(e=`${e} × (1 - ${i(I)}% from ${s.costHex.subPct.map(n=>o(n.src)).join(", ")})`),$.push(`Hexite Cost: ${e} = <b>${i(le)}</b>`)}const ge=s.costFlux.add.reduce((e,n)=>e+n.val,0),ve=s.costFlux.subPct.reduce((e,n)=>e+n.val,0),Se=Math.max(0,(h.costFlux+ge)*(1-ve/100));if((s.costFlux.add.length||s.costFlux.subPct.length)&&h.costFlux>0){let e=`${i(h.costFlux)}`;s.costFlux.add.length&&(e=`(${e} ${s.costFlux.add.map(n=>`${w(n.val)} [${o(n.src)}]`).join(" ")})`),s.costFlux.subPct.length&&(e=`${e} × (1 - ${i(ve)}% from ${s.costFlux.subPct.map(n=>o(n.src)).join(", ")})`),$.push(`Flux Cost: ${e} = <b>${i(Se)}</b>`)}let Me=h.dmg,re=`${i(Me)} base`;if(s.dmg.set.length){const e=s.dmg.set[s.dmg.set.length-1];Me=e.val,re=`${i(Me)} weapon override [${o(e.src)}]`}const xe=s.dmg.add.reduce((e,n)=>e+n.val,0),Ae=s.dmg.pct.reduce((e,n)=>e+n.val,0),ce=u.weapon?Me*(1+Ae/100)+xe:0;if(u.weapon&&(s.dmg.set.length||s.dmg.add.length||s.dmg.pct.length)){let e=re;if(s.dmg.pct.length){const v=P(s.dmg.pct);e=`${e} × (1 + ${i(Ae)}% from ${v})`}if(s.dmg.add.length){const v=s.dmg.add.map(a=>`+${i(a.val)} [${o(a.src)}]`).join(" ");e=s.dmg.pct.length?`(${e}) ${v}`:`${e} ${v}`}const n=s.dmg.add.length&&s.dmg.pct.length?'<span class="cc-formula-note">Flat bonus added AFTER % multipliers</span>':s.dmg.pct.length>1?'<span class="cc-formula-note">% damage buffs add together</span>':"";$.push(`Weapon Damage: ${e} = <b>${i(ce)}</b>${n}`)}const be=s.burst.set.length?s.burst.set[s.burst.set.length-1].val:h.burst;let de=h.period,ke=`${i(de,3)}s`;if(s.period.set.length){const e=s.period.set.reduce((n,v)=>v.val<n.val?v:n,s.period.set[0]);de=e.val,ke=`${i(de,3)}s weapon override [${o(e.src)}]`}const Be=s.atkSpd.pct.reduce((e,n)=>e+n.val,0),pe=Math.max(.01,1+Be/100),V=u.weapon&&de>0?de/pe:0,we=u.weapon&&V>0?ce*be/V:0;if(u.weapon&&(s.period.set.length||s.atkSpd.pct.length))if(s.atkSpd.pct.length){const e=P(s.atkSpd.pct),n=s.period.set.length?'<span class="cc-formula-note">Weapon swap sets base period before attack speed %</span>':"";$.push(`Attack Period: ${ke} ÷ (1 + ${i(Be)}% from ${e}) = <b>${i(V,3)}s</b>${n}`)}else $.push(`Attack Period: ${ke} (base ${i(h.period,3)}s) = <b>${i(V,3)}s</b>`);if(u.weapon&&(s.dmg.set.length||s.dmg.add.length||s.dmg.pct.length||s.burst.set.length||s.period.set.length||s.atkSpd.pct.length)&&Math.abs(we-h.dps)>.01){const e=be>1?` × ${be} burst`:"";$.push(`${u.weapon.targets==="Heal"?"HPS":"DPS"}: (${i(ce)}${e}) ÷ ${i(V,3)}s = <b>${i(we)}</b> (base ${i(h.dps)})`)}const Re=s.sight.add.reduce((e,n)=>e+n.val,0),Le=h.sight+Re;s.sight.add.length&&$.push(`Vision Range: ${i(h.sight)} + ${s.sight.add.map(e=>`${i(e.val)} [${o(e.src)}]`).join(" + ")} = <b>${i(Le)}</b>`);const te=s.range.add.reduce((e,n)=>e+n.val,0),Ce=u.weapon?h.range+te:0;if(u.weapon&&s.range.add.length){const e=[`${i(h.range)}`,...s.range.add.map(n=>`${w(n.val)} [${o(n.src)}]`)];$.push(`Attack Range: ${e.join(" ")} = <b>${i(Ce)}</b>`)}let He=h.splash;if(u.weapon&&(s.splash.set.length||s.splash.add.length)){const e=s.splash.set.length?s.splash.set[s.splash.set.length-1].val:h.splash,n=s.splash.add.reduce((v,a)=>v+a.val,0);He=e+n,$.push(`Splash Radius: <b>${i(He)}</b> (from ${[...s.splash.set,...s.splash.add].map(v=>o(v.src)).join(", ")})`)}const Ue=s.pierce.set.length?s.pierce.set[s.pierce.set.length-1].val:h.pierce,De=s.pierce.add.reduce((e,n)=>e+n.val,0),ue=u.weapon?Ue+De:0;if(u.weapon&&(s.pierce.set.length||s.pierce.add.length))if(s.pierce.set.length){const e=s.pierce.set[s.pierce.set.length-1],n=s.pierce.add.length?` + ${s.pierce.add.map(v=>`${i(v.val)} [${o(v.src)}]`).join(" + ")}`:"";$.push(`Armor Pierce: ${i(e.val)} [${o(e.src)}]${n} = <b>${i(ue)}</b>`)}else $.push(`Armor Pierce: ${i(h.pierce)} + ${s.pierce.add.map(e=>`${i(e.val)} [${o(e.src)}]`).join(" + ")} = <b>${i(ue)}</b>`);let Te=u.weapon?u.weapon.targets:"";if(u.weapon&&s.targets.set.length){const e=s.targets.set[s.targets.set.length-1];Te=e.val,$.push(`Targets: <b>${o(Te)}</b> [${o(e.src)}]`)}const Q=u.weapon&&Array.isArray(u.weapon.bonuses)?u.weapon.bonuses.map(e=>({vs:e.vs,mult:e.mult})):[];if(u.weapon&&s.bonusVs.set.length)for(const e of s.bonusVs.set){const n=Q.find(v=>v.vs===e.vs);n?n.mult=e.val:Q.push({vs:e.vs,mult:e.val}),$.push(`Bonus vs ${o(e.vs)}: <b>×${i(e.val)}</b> [${o(e.src)}]`)}const Oe=s.dr.add.reduce((e,n)=>e+n.val,0),ne=Math.min(100,Oe),Z=Math.max(0,1-ne/100);if(s.dr.add.length){const e=s.dr.add.map(v=>`${i(v.val)}% [${o(v.src)}]`).join(" + "),n=s.dr.add.length>1?`<span class="cc-formula-note">DR stacks ADDITIVELY in-game (Damage × ${i(Z)})</span>`:`<span class="cc-formula-note">Applies to both Health &amp; Shields (Damage × ${i(Z)})</span>`;$.push(`Damage Reduction: ${e} = <b>${i(ne)}%</b>${n}`)}const Ie=Math.min(100,s.splashDr.add.reduce((e,n)=>e+n.val,0));if(s.splashDr.add.length){const e=s.splashDr.add.map(n=>`${i(n.val)}% [${o(n.src)}]`).join(" + ");$.push(`Splash Resist: ${e} = <b>${i(Ie)}%</b><span class="cc-formula-note">AoE / splash hits only</span>`)}const Ee=s.lifesteal.add.reduce((e,n)=>e+n.val,0)*Y;if(s.lifesteal.add.length){let e=P(s.lifesteal.add);X>0&&(e=`(${e}) × ${i(Y)} [Healing Received]`),$.push(`Lifesteal: ${e} = <b>${i(Ee)}%</b><span class="cc-formula-note">Post-mitigation · overheal refills Shields</span>`)}const p=[];let l=0;for(const e of s.cdr.cdrPct){const n=e.val<100?100/(100-e.val)-1:10;l+=n,p.push(`${i(n*100,1)}% haste from -${i(e.val)}% [${o(e.src)}]`)}for(const e of[...s.cdr.cdHaste,...s.cdr.add]){const n=e.val/100;l+=n,p.push(`${i(e.val)}% haste [${o(e.src)}]`)}const b=l>0?(1-1/(1+l))*100:0;p.length&&$.push(`Ability CDR: Base CD ÷ (1 + ${i(l*100,1)}% from ${p.join(" + ")}) = <b>-${i(b,1)}% cooldown</b><span class="cc-formula-note">Diminishing returns in denominator</span>`);let g=null;if(u.secondaryWeapon){const e=u.secondaryWeapon,n=Number(e.damage||0),v=Number(e.burst||1),a=Number(e.period||0),m=Number(e.range||0),x=Number(e.pierce||0),S=n*(1+Ae/100)+xe,M=a>0?a/pe:0,H=M>0?S*v/M:0,U=m+te,G=x+De;g={name:e.name,targets:e.targets,baseDmg:n,dmg:S,burst:v,basePeriod:a,period:M,baseDps:Number(e.dps||0),dps:H,baseRange:m,range:U,splash:Number(e.splash||0),pierce:G,bonuses:Array.isArray(e.bonuses)?e.bonuses:[]}}const c=h.hp+h.shields,k=ne<99.9?(K+j)/(1-ne/100):K+j;return Math.abs(k-c)>.5&&$.push(`Effective HP: (${i(K)} HP + ${i(j)} Sh)${ne>0?` ÷ (1 - ${i(ne)}% DR)`:""} = <b>${i(k,0)}</b>`),{base:h,out:{hp:K,shields:j,armor:N,hpRegen:se,shieldRegen:J,inCombatShieldRegen:ie,energy:z,energyRegenAdd:F,energyRegenPct:W,speed:q,sight:Le,costHex:le,costFlux:Se,dmg:ce,burst:be,period:V,dps:we,range:Ce,splash:He,pierce:ue,weaponTargets:Te,bonuses:Q,secondary:g,dr:ne,splashDr:Ie,lifesteal:Ee,healMultPct:X,cdr:b,cdHasteSum:l,baseEhp:c,ehp:k},formulas:$,specials:f,armyBonuses:C,activeCount:A.length}}function ds(d,y,r,u="",h=""){const s=Math.abs(r-y)>.005&&i(r)!==i(y),f=r-y,C=f>0?"+":"";let A="";if(s&&(A=`${C}${i(f)}${u}`,y>0&&u!=="%")){const $=(r-y)/y*100;Math.abs($)>=.5&&(A+=` (${$>0?"+":""}${i($,1)}%)`)}return`
      <div class="cc-stat-tile ${s?"buffed":""}">
        <span class="cc-st-lbl">${o(d)}</span>
        <span class="cc-st-val">
          <span>${i(r)}${u}</span>
          ${s?`<span class="cc-st-base">${i(y)}${u}</span>`:""}
        </span>
        ${s?`<span class="cc-st-delta">${o(A)}</span>`:h?`<span class="cc-st-sub">${o(h)}</span>`:""}
      </div>
    `}globalThis.coopCalcPage=async function(d){d.replaceChildren(el("div",{class:"cc-empty-msg"},"Loading Co-op Unit Calculator…"));const y=D("units").catch(()=>null),r=await D("coop_calc");if(!d.isConnected)return;if(!r||!Array.isArray(r.commanders)||!r.commanders.length){d.replaceChildren(el("h1",{},"Co-op Unit Calculator"),empty("Co-op calculator dataset could not be loaded",'<a href="#coop">Back to Galactic War</a>'));return}const u=String(r.build||"27273718"),h=r.commanders.reduce((p,l)=>p+(l.units||[]).length,0),s=r.modifiers.filter(p=>p.cat==="item"||p.cat==="mastery"||p.cat==="topbar").length,f=r.modifiers.filter(p=>p.cat==="sector").length,C=new URLSearchParams(location.search),A=p=>typeof QUERY<"u"&&QUERY.get(p)||C.get(p)||"",$=A("cmd"),w=A("unit"),P=A("m"),E=p=>String(p||"").trim().toLowerCase().replace(/[\s_]+/g,"-"),j={"prefect-aster":"aster",protectorate:"aster",grell:"vynthra",legion:"galavax",xol:"anrubic"}[E($)]||E($),N=r.commanders.find(p=>E(p.id)===j||E(p.name)===j)||r.commanders[0],z=E(w),q=z&&N.units.find(p=>E(p.key)===z||E(p.name)===z)||N.units[0]||null,X=q?is(r,P,N,q):{},Y=new Set;let oe=!1;const t={cmdId:N.id,unitKey:q?q.key:null,activeMods:X,onlyApplicable:!0,stickyMathOpen:!1,activePreset:Object.keys(X).length?"":"base",synergyOpen:!0,compareOpen:!1,compareMode:"live",snapA:null,pickB:{cmdId:N.id,unitKey:(N.units[1]||N.units[0]||{}).key||null,preset:"base"}};let se=null,J={},ie=null,F={},W=null;const T=p=>r.commanders.find(l=>l.id===p)||r.commanders[0],I=(p,l)=>p.units.find(b=>b.key===l)||p.units[0],le=el("a",{class:"cc-hero-link",href:`#commander/${N.id}`},`${N.name} Profile →`),ge=el("button",{type:"button",class:"cc-btn cc-toolbar-btn",id:"copyBuildLinkBtn"},el("span",{"data-btn-lbl":""},"Copy Build Link")),ve=el("button",{type:"button",class:"cc-btn cc-toolbar-btn",id:"copyDiscordBtn"},el("span",{"data-btn-lbl":""},"Copy Discord Summary")),Se=el("button",{type:"button",class:"cc-btn cc-toolbar-btn",id:"compareToggleBtn","aria-expanded":"false"},"Compare Build / Unit"),Me=el("header",{class:"cc-hero",style:{"--m":'url("/static/game/keyart/star-map-bridge-dark.webp")'}},el("div",{class:"cc-hero-row"},el("div",{class:"cc-hero-in"},el("h1",{},"Co-op Unit Calculator"),el("p",{class:"cc-lead"},"Live unit stats, upgrades, items, and Galactic War masteries.")),el("div",{class:"cc-hero-acts"},el("a",{class:"cc-hero-link",href:"#coop"},"← Galactic War"),le,el("button",{type:"button",class:"cc-hero-link","data-jump-target":"formulaGuide"},"Formulas"))),el("div",{class:"cc-hero-bottom"},el("div",{class:"cc-meta-strip"},el("span",{},el("b",{},String(r.commanders.length))," Commanders"),el("span",{},el("b",{},String(h))," Units"),el("span",{},el("b",{},String(s))," Items & Powers"),el("span",{},el("b",{},String(f))," System Masteries"),el("span",{class:"cc-pill live"},`Build ${u}`)),el("div",{class:"cc-toolbar",role:"toolbar","aria-label":"Build share and compare tools"},ge,ve,Se))),re=el("div",{class:"cc-sticky-bar",id:"stickyStatsBar"}),xe=el("div",{class:"cc-sticky-dock",id:"stickyStatsDock","aria-live":"polite"},re),Ae=el("section",{class:"cc-cmd-strip",id:"cmdStrip","aria-label":"Commanders"}),ce=el("section",{class:"cc-box cc-compare-panel",id:"comparePanel",hidden:!0,"aria-label":"Side-by-Side Build Comparison"}),be=el("h2",{id:"rosterTitle"},"Units"),de=el("span",{class:"cc-pill neutral",id:"rosterCount"},"0"),ke=el("div",{class:"cc-unit-list",id:"unitList"}),Be=el("aside",{class:"cc-box cc-roster-aside",id:"rosterAside"},el("div",{class:"cc-box-head"},be,de),ke),pe=el("section",{class:"cc-box cc-detail-col",id:"unitDetail"}),V=el("section",{class:"cc-box cc-mod-col",id:"modPanel"}),we=el("section",{class:"cc-calc-grid"},Be,pe,V),Re=el("section",{class:"cc-guide-box",id:"formulaGuide","aria-label":"How ZeroSpace Calculates Stats"});d.replaceChildren(Me,xe,Ae,ce,we,Re),y.then(p=>{if(p&&Array.isArray(p.units))for(const l of p.units)l&&l.key&&Y.add(l.key);if(oe=!0,d.isConnected){const l=T(t.cmdId),b=I(l,t.unitKey);ue(l,b)}});function Le(){const p=document.querySelector("#top, #bar");if(!p)return 0;const l=getComputedStyle(p);if(l.display==="none"||l.visibility==="hidden"||l.position!=="sticky"&&l.position!=="fixed")return 0;const b=p.getBoundingClientRect();return b.height>0?Math.round(b.height):0}function te(){if(!d.isConnected)return;const p=Le();xe.style.setProperty("--cc-sticky-top",p+"px");const b=pe.getBoundingClientRect().bottom<=p+14;xe.classList.toggle("show",b);const g=re.querySelector(".cc-sticky-in"),c=b?Math.min((g||re).getBoundingClientRect().height,140):0,k=b?Math.round(p+c+12):Math.max(14,p+14);Be.style.setProperty("--cc-roster-top",k+"px")}function Ce(){if(typeof IntersectionObserver>"u")return;W&&W.disconnect();const p=Le();W=new IntersectionObserver(()=>{te()},{threshold:0,rootMargin:`-${p+8}px 0px 0px 0px`}),W.observe(pe)}function He(){Ae.innerHTML=r.commanders.map(p=>`
        <button type="button" class="cc-cmd-card ${p.id===t.cmdId?"on":""}" style="--c:${p.accent}" data-cmd="${o(p.id)}">
          <img class="cport" src="${o(p.heroPic)}" alt="${o(p.name)}" width="46" height="46">
          <div class="cinfo">
            <div class="cname">
              ${p.emblem?`<img class="cemb" src="${o(p.emblem)}" alt="" width="16" height="16">`:""}
              <span>${o(p.name)}</span>
            </div>
            <div class="crace">${o(p.race)} · ${p.units.length} units</div>
          </div>
        </button>
      `).join("")}function Ue(p,l){be.textContent=`${p.name} Roster`,de.textContent=`${p.units.length} units`,ke.innerHTML=p.units.map(b=>{let g="Support";return b.weapon&&b.weapon.dps?(g=`${i(b.weapon.dps)} ${b.weapon.targets==="Heal"?"HPS":"DPS"}`,b.weapon.targets==="Heal"&&b.secondaryWeapon&&b.secondaryWeapon.dps&&(g+=` · ${i(b.secondaryWeapon.dps)} DPS`)):b.weaponNote&&(g="Charge / AoE"),`
          <button type="button" class="cc-urow ${b.key===l.key?"on":""}" style="--c:${p.accent}" data-pick-unit="${o(b.key)}">
            <img class="cc-upic" src="${o(b.picUrl)}" alt="${o(b.name)}" width="46" height="46">
            <div class="cc-umeta">
              <div class="cc-uname">${o(b.name)}</div>
              <div class="cc-usub">
                <span>${o(b.role)}</span>
                <span>HP ${i(b.hp)}${b.shields?`+${i(b.shields)}`:""}</span>
                <span>${g}</span>
              </div>
            </div>
          </button>
        `}).join("")}function De(p,l,b){const{base:g,out:c,formulas:k,armyBonuses:e,activeCount:n}=b,v=l.weapon,a=`${p.id}:${l.key}`,m=se===a,x={};function S(U,G,O,R,L="",me="green"){const B=i(R)+L;x[U]=B;const $e=Math.abs(R-O)>.005&&i(R)!==i(O),he=m&&J[U]!==void 0&&J[U]!==B;let ae="";if($e){const ye=R-O;ae=`${ye>0?"+":""}${i(ye)}${L}`}return`<span class="${["cc-schip",$e?me==="amber"?"amber":"buffed":"",he?"flash":""].filter(Boolean).join(" ")}" data-sstat="${U}"><span class="sk">${o(G)}</span><span class="sv">${o(B)}</span>${ae?`<span class="sd">${o(ae)}</span>`:""}</span>`}const M=[S("hp","HP",g.hp,c.hp),...c.shields>0||g.shields>0?[S("shields","Sh",g.shields,c.shields)]:[],S("ehp","EHP",c.baseEhp,c.ehp),S("armor","Arm",g.armor,c.armor),...v?[S("dps",v.targets==="Heal"?"HPS":"DPS",g.dps,c.dps),S("dmg","Dmg",g.dmg,c.dmg),S("period","Per",g.period,c.period,"s")]:[],S("speed","Spd",g.speed,c.speed),...v&&Math.abs(c.range-g.range)>1e-4?[S("range","Rng",g.range,c.range)]:[],...Math.abs(c.sight-g.sight)>1e-4?[S("sight","Sight",g.sight,c.sight)]:[],...c.hpRegen>0&&Math.abs(c.hpRegen-g.hpRegen)>1e-4?[S("hpRegen","HP/s",g.hpRegen,c.hpRegen)]:[],...c.shields>0&&c.shieldRegen>0&&Math.abs(c.shieldRegen-g.shieldRegen)>1e-4?[S("shRegen","Sh/s",g.shieldRegen,c.shieldRegen)]:[],...c.dr>0?[S("dr","DR",0,c.dr,"%","amber")]:[],...c.splashDr>0?[S("splashDr","AoE Res",0,c.splashDr,"%","amber")]:[],...c.cdr>0?[S("cdr","CDR",0,c.cdr,"%","amber")]:[],...c.lifesteal>0?[S("ls","LS",0,c.lifesteal,"%","amber")]:[],...c.pierce>0&&Math.abs(c.pierce-g.pierce)>1e-4?[S("pierce","Pierce",g.pierce,c.pierce,"","amber")]:[],...e.length?[`<span class="cc-schip amber" data-sstat="econ"><span class="sk">Army</span><span class="sv">+${e.length}</span></span>`]:[]];se=a,J=x;const H=Object.keys(t.activeMods).length;re.style.setProperty("--c",p.accent),re.innerHTML=`
        <div class="cc-sticky-in">
          <div class="cc-ss-unit">
            <img class="cc-ss-pic" src="${o(l.picUrl)}" alt="${o(l.name)}" width="38" height="38">
            <div class="cc-ss-name-col">
              <span class="cc-ss-name">${o(l.name)}</span>
              <span class="cc-ss-sub">${n} active buff${n===1?"":"s"}</span>
            </div>
          </div>
          <div class="cc-ss-chips">${M.join("")}</div>
          <div class="cc-ss-acts">
            <button type="button" class="cc-btn ${t.stickyMathOpen?"active":""}" id="stickyMathBtn" aria-expanded="${String(t.stickyMathOpen)}">Math ${t.stickyMathOpen?"▴":"▾"}</button>
            ${H>0?'<button type="button" class="cc-btn danger" id="stickyResetBtn">Reset buffs</button>':""}
            <button type="button" class="cc-btn" id="stickyTopBtn">▲ Full card</button>
          </div>
        </div>
        ${t.stickyMathOpen?`
          <div class="cc-ss-math" id="stickyMathPanel">
            <div class="cc-ss-math-in">
              ${k.length?k.map(U=>`<div class="cc-formula-row">${U}</div>`).join(""):'<div class="cc-formula-row" style="color:var(--mute)">No modified stats.</div>'}
              ${e.length?`<div class="cc-formula-row" style="border-left-color:var(--cc-green)">Army &amp; Economy: ${e.map(U=>`<b>${o(U.text)}</b> [${o(U.name)}]`).join(" · ")}</div>`:""}
            </div>
          </div>
        `:""}
      `,te()}function ue(p,l){const b=_(r,t.activeMods,p,l),{base:g,out:c,formulas:k,specials:e,armyBonuses:n,activeCount:v}=b,a=l.weapon,m=`${p.id}:${l.key}`,x=ie===m,S={},M=(B,$e,he,ae,fe="",ye="")=>{const Pe=i(ae)+fe;S[B]=Pe;const ps=x&&F[B]!==void 0&&F[B]!==Pe,Je=ds($e,he,ae,fe,ye);return ps?Je.replace('class="cc-stat-tile ','class="cc-stat-tile flash '):Je},H=c.energy>0&&c.energyRegenAdd>0?`Regen +${i(c.energyRegenAdd*(1+c.energyRegenPct/100))}/s`:"",U=[M("hp","Health",g.hp,c.hp,"",c.hpRegen>0?`Regen ${i(c.hpRegen)}/s`:""),...c.shields>0||g.shields>0?[M("shields","Shields",g.shields,c.shields,"",c.shields>0&&c.shieldRegen>0?`Regen ${i(c.shieldRegen)}/s`:"")]:[],M("ehp","Effective HP",c.baseEhp,c.ehp,"",c.dr>0?`Incl. ${i(c.dr)}% DR`:"HP + Shields"),M("armor","Armor",g.armor,c.armor),...a?[M("dps",c.weaponTargets==="Heal"?"HPS":"DPS",g.dps,c.dps,"",a.name),M("dmg","Damage / Shot",g.dmg,c.dmg,"",c.burst>1?`Burst ×${c.burst}`:c.weaponTargets),M("period","Attack Period",g.period,c.period,"s",c.period>0?`${i(1/c.period)} atk/s`:""),M("range","Range",g.range,c.range,"",a.splash>0||c.splash>0?`Splash ${i(c.splash)}`:"")]:[],M("speed","Move Speed",g.speed,c.speed),...Math.abs(c.sight-g.sight)>1e-4?[M("sight","Vision Range",g.sight,c.sight)]:[],...c.hpRegen>0||g.hpRegen>0?[M("hpRegen","HP Regen",g.hpRegen,c.hpRegen,"/s",`${i(c.hpRegen*3)} per 3s tick`)]:[],...c.shields>0&&(c.shieldRegen>0||g.shieldRegen>0)?[M("shieldRegen","Shield Regen",g.shieldRegen,c.shieldRegen,"/s",`${i(c.shieldRegen*3)} per 3s tick`)]:[],...c.energy>0||g.energy>0?[M("energy","Max Energy",g.energy,c.energy,"",H)]:[],...c.energy>0&&c.energyRegenPct>0?[M("energyRegen","Energy Regen",0,c.energyRegenPct,"%")]:[],...c.pierce>0?[M("pierce","Armor Pierce",g.pierce,c.pierce)]:[],...c.dr>0?[M("dr","Damage Reduction",0,c.dr,"%","Additive DR · incl. Shields")]:[],...c.splashDr>0?[M("splashDr","Splash Resist",0,c.splashDr,"%","AoE hits only")]:[],...c.lifesteal>0?[M("lifesteal","Lifesteal",0,c.lifesteal,"%","Post-mitigation · → Shields")]:[],...c.healMultPct>0?[M("healMult","Healing Received",0,c.healMultPct,"%","Scales Regen & Lifesteal")]:[],...c.cdr>0?[M("cdr","Ability CDR",0,c.cdr,"%",`÷${i(1+c.cdHasteSum)} cooldown`)]:[],...g.costHex>0&&Math.abs(c.costHex-g.costHex)>.1?[M("costHex","Hexite Cost",g.costHex,c.costHex)]:[],...g.costFlux>0&&Math.abs(c.costFlux-g.costFlux)>.1?[M("costFlux","Flux Cost",g.costFlux,c.costFlux)]:[]];ie=m,F=S;const G=a&&c.bonuses&&c.bonuses.length?c.bonuses.map(B=>`×${i(B.mult)} vs ${B.vs}`).join(" · "):"",O=a&&c.weaponTargets&&c.weaponTargets!==a.targets,R=!!(a&&c.secondary&&!O&&(c.weaponTargets==="Ground"&&(c.secondary.targets==="Air"||c.secondary.targets==="Ground & Air")||c.weaponTargets==="Air"&&(c.secondary.targets==="Ground"||c.secondary.targets==="Ground & Air"))),L=c.secondary,me=L?(()=>{const B=(he,ae,fe,ye="")=>{const Pe=Math.abs(fe-ae)>.005&&i(fe)!==i(ae);return`<span class="cc-sec-stat ${Pe?"buffed":""}"><span class="k">${o(he)}</span> <b>${i(fe)}${ye}</b>${Pe?`<small>${i(ae)}${ye}</small>`:""}</span>`},$e=L.bonuses&&L.bonuses.length?`<span class="cc-pill amber">${o(L.bonuses.map(he=>`×${i(he.mult)} vs ${he.vs}`).join(" · "))}</span>`:"";return`
          <div class="cc-sec-weapon" id="secondaryWeaponRow">
            <div class="cc-sec-hd">
              <span class="cc-sec-tag">Secondary Weapon</span>
              <b>${o(L.name)}</b>
              <span class="cc-pill slot">${o(L.targets)}</span>
              ${$e}
            </div>
            <div class="cc-sec-stats">
              ${B("DPS",L.baseDps,L.dps)}
              ${B("Dmg",L.baseDmg,L.dmg)}
              ${B("Period",L.basePeriod,L.period,"s")}
              ${B("Range",L.baseRange,L.range)}
              ${L.splash>0?`<span class="cc-sec-stat"><span class="k">Splash</span> <b>${i(L.splash)}</b></span>`:""}
              ${L.pierce>0?`<span class="cc-sec-stat buffed"><span class="k">Pierce</span> <b>${i(L.pierce)}</b></span>`:""}
            </div>
          </div>
        `})():"";pe.innerHTML=`
        <div class="cc-unit-hero" style="--c:${p.accent}">
          <img class="cc-bigpic" src="${o(l.picUrl)}" alt="${o(l.name)}" width="104" height="104">
          <div style="min-width:0">
            <div class="cc-uh-top">
              <h2>${o(l.name)}</h2>
              <div class="cc-uh-acts">
                ${oe&&Y.has(l.key)?`<a class="cc-btn cc-unit-link" href="#unit/${encodeURIComponent(l.key)}">1v1 Unit Page →</a>`:""}
                <button type="button" class="cc-btn" data-jump-target="formulaGuide">Formulas</button>
              </div>
            </div>
            <div class="cc-uh-tags">
              <span class="cc-pill neutral">${o(p.name)} (${o(p.race)})</span>
              ${(l.tags||[]).map(B=>`<span class="cc-pill slot">${o(B)}</span>`).join("")}
              ${O?`<span class="cc-pill live">${o(c.weaponTargets)}</span>`:""}
              ${R?'<span class="cc-pill live">Ground &amp; Air</span>':""}
              ${G?`<span class="cc-pill amber">${o(G)}</span>`:""}
            </div>
            <div class="cc-uh-cost">
              ${l.cost&&(l.cost.hexite||l.cost.flux)?`<span>Cost: <b>${i(c.costHex)}</b> Hexite${l.cost.flux?` / <b>${i(c.costFlux)}</b> Flux`:""}</span>`:`<span><b>${o(l.role)}</b></span>`}
              ${l.supply?`<span>Supply: <b>${l.supply}</b></span>`:""}
              ${l.buildTime?`<span>Build: <b>${l.buildTime}s</b></span>`:""}
              <span>Sight: <b>${i(c.sight)}</b></span>
              <span>Active Buffs: <b>${v}</b></span>
            </div>
          </div>
        </div>

        <div class="cc-stat-grid">${U.join("")}</div>

        ${me}

        ${l.weaponNote?`<div class="cc-weapon-note" id="unitWeaponNote">${o(l.weaponNote)}</div>`:""}

        ${n.length?`
          <div class="cc-army-bonuses" id="armyBonusesStrip">
            <div class="cc-army-bonuses-hd">
              <span>Army &amp; Economy (${n.length})</span>
            </div>
            <div class="cc-army-bonuses-list">
              ${n.map(B=>`
                <span class="cc-army-bonus-chip">
                  <img src="${o(B.icon)}" alt="" width="20" height="20">
                  <span><b>${o(B.text)}</b> <small>${o(B.name)}${B.lvTxt?` (${o(B.lvTxt)})`:""} · ${o(B.slot)}</small></span>
                </span>
              `).join("")}
            </div>
          </div>
        `:""}

        ${e.length?`
          <div class="cc-specials-box">
            ${e.map(B=>`<span class="cc-special-chip">${o(B.text)}</span>`).join("")}
          </div>
        `:""}

        ${Te(p,l)}

        <details class="cc-formula-box" ${k.length?"open":""}>
          <summary>
            <span>Formula Breakdown (${k.length})</span>
          </summary>
          <div class="cc-formula-list">
            ${k.length?k.map(B=>`<div class="cc-formula-row">${B}</div>`).join(""):`<div class="cc-formula-row" style="color:var(--mute)">Base stats (Build ${o(u)}).</div>`}
          </div>
        </details>
      `,De(p,l,b),Q(p,l,b)}function Te(p,l){const b=Ye(r,t.activeMods,p,l);if(!b.length)return"";const c=b.slice(0,3).every(k=>(t.activeMods[k.mod.id]||0)>=k.evalLv);return`
        <section class="cc-synergy-box" id="synergyPlanner" aria-label="Best System Masteries for ${o(l.name)}">
          <div class="cc-synergy-hd">
            <button type="button" class="cc-synergy-toggle" id="synergyToggleBtn" aria-expanded="${String(t.synergyOpen)}">
              <span class="cc-synergy-chev">${t.synergyOpen?"▾":"▸"}</span>
              <span>Best System Masteries for ${o(l.name)}</span>
              <span class="cc-pill neutral">Top ${b.length} at Max Stack</span>
            </button>
            <div class="cc-synergy-acts">
              <button type="button" class="cc-btn ${c?"active":""}" id="applyTop3SynergyBtn">
                ${c?"Top 3 Applied ✓":"Apply Top 3"}
              </button>
              <a class="cc-btn cc-galaxy-btn" href="#galaxy">View on Galactic Map →</a>
            </div>
          </div>
          ${t.synergyOpen?`
            <div class="cc-synergy-list">
              ${b.map((k,e)=>{const v=(t.activeMods[k.mod.id]||0)>=k.evalLv;return`
                  <div class="cc-synergy-row ${v?"on":""}">
                    <span class="cc-syn-rank">#${e+1}</span>
                    <img class="cc-syn-ico" src="${o(k.mod.icon)}" alt="" width="24" height="24">
                    <div class="cc-syn-main">
                      <div class="cc-syn-title">
                        <b>${o(k.mod.name)}</b>
                        <span class="cc-syn-lv">×${k.evalLv}</span>
                        ${We(k.mod)}
                      </div>
                      <div class="cc-syn-impacts">
                        ${k.impacts.map(a=>`<span class="cc-pill live">${o(a)}</span>`).join("")}
                      </div>
                    </div>
                    <div class="cc-syn-btns">
                      <button type="button" class="cc-btn ${v?"active":""}" data-syn-apply="${o(k.mod.id)}" data-syn-lv="${k.evalLv}">
                        ${v?"Active ✓":"Apply"}
                      </button>
                    </div>
                  </div>
                `}).join("")}
            </div>
          `:""}
        </section>
      `}function Q(p,l,b){if(Se.classList.toggle("active",t.compareOpen),Se.setAttribute("aria-expanded",String(t.compareOpen)),!t.compareOpen){ce.hidden=!0;return}ce.hidden=!1,t.snapA||(t.snapA={cmdId:p.id,unitKey:l.key,activeMods:{...t.activeMods}});const g=T(t.snapA.cmdId),c=I(g,t.snapA.unitKey),k=_(r,t.snapA.activeMods,g,c);let e=p,n=l,v=b;if(t.compareMode==="pick"){e=T(t.pickB.cmdId),n=I(e,t.pickB.unitKey),t.pickB.cmdId=e.id,t.pickB.unitKey=n.key;let R={};t.pickB.preset==="same"?R={...t.snapA.activeMods}:t.pickB.preset==="endgame"&&(R=Fe("endgame",r,{},e,n)),v=_(r,R,e,n)}const a=k.out,m=v.out,x=a.costHex+a.costFlux,S=m.costHex+m.costFlux,M=x>0&&a.dps>0?a.dps/x*100:0,H=S>0&&m.dps>0?m.dps/S*100:0,U=x>0?a.ehp/x*100:0,G=S>0?m.ehp/S*100:0,O=[{label:"Health (HP)",av:a.hp,bv:m.hp,dp:0},...a.shields>0||m.shields>0?[{label:"Shields",av:a.shields,bv:m.shields,dp:0}]:[],{label:"Effective HP",av:a.ehp,bv:m.ehp,dp:0},{label:"Armor",av:a.armor,bv:m.armor,dp:1},{label:a.weaponTargets==="Heal"||m.weaponTargets==="Heal"?"Primary DPS / HPS":"Primary DPS",av:a.dps,bv:m.dps,dp:1},...a.secondary||m.secondary?[{label:"Secondary DPS",av:a.secondary?a.secondary.dps:0,bv:m.secondary?m.secondary.dps:0,dp:1}]:[],{label:"Attack Period",av:a.period,bv:m.period,suffix:"s",dp:2,lowerIsBetter:!0},{label:"Attack Range",av:a.range,bv:m.range,dp:1},{label:"Move Speed",av:a.speed,bv:m.speed,dp:2},{label:"Total Cost",av:x,bv:S,dp:0,lowerIsBetter:!0,fmtZero:"Hero / Free"},...M>0||H>0?[{label:"DPS / 100 Cost",av:M,bv:H,dp:1}]:[],...U>0||G>0?[{label:"EHP / 100 Cost",av:U,bv:G,dp:0}]:[]];ce.innerHTML=`
        <div class="cc-cmp-hd">
          <div class="cc-cmp-hd-left">
            <h2>Side-by-Side Build Compare</h2>
            <div class="cc-cmp-tabs" role="tablist" aria-label="Compare mode">
              <button type="button" class="cc-btn cc-cmp-tab ${t.compareMode==="live"?"active":""}" data-cmp-mode="live">vs Live Build</button>
              <button type="button" class="cc-btn cc-cmp-tab ${t.compareMode==="pick"?"active":""}" data-cmp-mode="pick">Pick Unit B</button>
            </div>
          </div>
          <div class="cc-cmp-hd-right">
            <button type="button" class="cc-btn" id="cmpPinABtn">Pin Current as A</button>
            <button type="button" class="cc-btn" id="cmpSwapBtn">Swap A ↔ B</button>
            <button type="button" class="cc-btn" id="cmpCloseBtn" aria-label="Close comparison">Close ✕</button>
          </div>
        </div>

        <div class="cc-cmp-cards">
          <div class="cc-cmp-side" style="--c:${g.accent}">
            <span class="cc-cmp-badge">Snapshot A</span>
            <div class="cc-cmp-unit">
              <img src="${o(c.picUrl)}" alt="${o(c.name)}" width="42" height="42">
              <div class="cc-cmp-meta">
                <b>${o(c.name)}</b>
                <span>${o(g.name)} · ${k.activeCount} buff${k.activeCount===1?"":"s"}</span>
              </div>
            </div>
            ${t.compareMode==="live"?'<p class="cc-cmp-hint">Change buffs or pick another unit below to see live deltas vs A.</p>':""}
          </div>

          <div class="cc-cmp-side" style="--c:${e.accent}">
            <span class="cc-cmp-badge b">${t.compareMode==="live"?"Build B · Live":"Build B · Custom"}</span>
            <div class="cc-cmp-unit">
              <img src="${o(n.picUrl)}" alt="${o(n.name)}" width="42" height="42">
              <div class="cc-cmp-meta">
                <b>${o(n.name)}</b>
                <span>${o(e.name)} · ${v.activeCount} buff${v.activeCount===1?"":"s"}</span>
              </div>
            </div>
            ${t.compareMode==="pick"?`
              <div class="cc-cmp-pickers">
                <select class="cc-cmp-select" id="cmpPickCmdB" aria-label="Build B commander">
                  ${r.commanders.map(R=>`<option value="${o(R.id)}" ${R.id===e.id?"selected":""}>${o(R.name)}</option>`).join("")}
                </select>
                <select class="cc-cmp-select" id="cmpPickUnitB" aria-label="Build B unit">
                  ${e.units.map(R=>`<option value="${o(R.key)}" ${R.key===n.key?"selected":""}>${o(R.name)}</option>`).join("")}
                </select>
                <select class="cc-cmp-select" id="cmpPickPresetB" aria-label="Build B loadout">
                  <option value="base" ${t.pickB.preset==="base"?"selected":""}>Base (Lv1)</option>
                  <option value="same" ${t.pickB.preset==="same"?"selected":""}>Same buffs as A</option>
                  <option value="endgame" ${t.pickB.preset==="endgame"?"selected":""}>Max Endgame</option>
                </select>
              </div>
            `:""}
          </div>
        </div>

        <div class="cc-cmp-grid">
          ${O.map(R=>{const L=rs(R.av,R.bv,{suffix:R.suffix||"",dp:R.dp,lowerIsBetter:R.lowerIsBetter}),me=B=>R.fmtZero&&Math.abs(B)<1e-6?R.fmtZero:`${i(B,R.dp)}${R.suffix||""}`;return`
              <div class="cc-cmp-tile ${L.cls}">
                <span class="cc-cmp-lbl">${o(R.label)}</span>
                <div class="cc-cmp-vals">
                  <span class="cc-cmp-a" title="Snapshot A">${o(me(R.av))}</span>
                  <span class="cc-cmp-arrow">→</span>
                  <span class="cc-cmp-b" title="Build B">${o(me(R.bv))}</span>
                </div>
                <span class="cc-cmp-delta ${L.cls}">${o(L.text)}</span>
              </div>
            `}).join("")}
        </div>
      `}function Oe(p,l){const b=r.modifiers.filter(n=>n.cmd&&n.cmd!==p.id?!1:t.onlyApplicable?ee(n,p.id,l,t.activeMods):!0),g=Ge.map(n=>{const v=b.filter(a=>a.cat===n).length;return v?`<button type="button" class="cc-jump-pill" data-jump-target="mod-cat-${n}">${o(Xe[n]||je[n])} <span class="jc">${v}</span></button>`:""}).filter(Boolean);g.push(`<button type="button" class="cc-jump-pill" data-jump-target="formulaGuide">Formulas <span class="jc">${(r.formulas||[]).length}</span></button>`);const c=Ge.map(n=>{const v=b.filter(a=>a.cat===n);return v.length?`
          <div class="cc-mod-group" id="mod-cat-${n}">
            <div class="cc-mod-group-hd">
              <h3>
                <span>${o(je[n])}</span>
                <span class="cc-pill neutral">${v.length}</span>
              </h3>
              ${n==="sector"?'<a class="cc-sector-map-link" href="#galaxy">See mastery planets on Galactic Map →</a>':""}
            </div>
            ${n==="sector"?`<p class="cc-sector-note">${o(Ve)}</p>`:""}
            ${n==="upgrade"&&p.id==="anrubic"?'<p class="cc-sector-note">World Forge: up to 8 upgrades</p>':""}
            <div class="cc-mod-cards">
              ${v.map(a=>{const m=t.activeMods[a.id]||0,x=m>0,S=ee(a,p.id,l,t.activeMods),M=a.cat==="sector",H=x?m:a.defaultLv||a.maxLv||1,U=`cc-chk-${a.id}`,G=[a.levelReq?`Lv ${a.levelReq}`:"",a.unitLabel||"",S?"":"Other unit"].filter(Boolean).join(" · ");return`
                  <div class="cc-mcard ${x?"on":""} ${S?"":"dim"}" data-mcard="${o(a.id)}">
                    <div class="cc-mcard-top">
                      <input type="checkbox" id="${o(U)}" class="cc-mcheck" data-mod-toggle="${o(a.id)}" ${x?"checked":""} aria-label="Enable ${o(a.name)}">
                      <img class="cc-mico" src="${o(a.icon)}" alt="${o(a.name)}" width="28" height="28">
                      <div class="cc-mhead">
                        <div class="cc-mhead-row">
                          <label class="cc-mname" for="${o(U)}">${o(a.name)}</label>
                          ${ns(a)}
                          ${We(a)}
                          ${a.slotType==="TOPBAR"?'<span class="cc-pill topbar">Topbar</span>':""}
                        </div>
                        <div class="cc-mdesc" data-mdesc="${o(a.id)}">${o(Ne(a,H,l))}${G?` <span class="cc-mtarget">· ${o(G)}</span>`:""}</div>
                      </div>
                    </div>
                    ${M?`
                      <div class="cc-mstepper">
                        <button type="button" class="cc-step-btn" data-mod-step="${o(a.id)}" data-delta="-1" aria-label="Decrease stacks for ${o(a.name)}">−</button>
                        <input type="range" min="0" max="${a.maxLv}" value="${m}" data-mod-lv="${o(a.id)}" aria-label="Active stacks for ${o(a.name)}">
                        <button type="button" class="cc-step-btn" data-mod-step="${o(a.id)}" data-delta="1" aria-label="Increase stacks for ${o(a.name)}">+</button>
                        <b data-mlv-txt="${o(a.id)}">${m}/${a.maxLv}</b>
                      </div>
                    `:a.maxLv>1?`
                      <label class="cc-mslider">
                        <input type="range" min="1" max="${a.maxLv}" value="${H}" data-mod-lv="${o(a.id)}" aria-label="${o(a.lvLabel||"Lv")} for ${o(a.name)}">
                        <b data-mlv-txt="${o(a.id)}">${o(a.lvLabel||"Lv")} ${H}/${a.maxLv}</b>
                      </label>
                    `:""}
                  </div>
                `}).join("")}
            </div>
          </div>
        `:""}).join(""),e=r.modifiers.filter(n=>t.activeMods[n.id]&&ee(n,p.id,l,t.activeMods)).length===0?"base":t.activePreset;V.innerHTML=`
        <div class="cc-mod-controls">
          <div class="cc-mod-controls-left">
            <h2>Modifiers for ${o(l.name)}</h2>
            <button type="button" class="cc-btn ${t.onlyApplicable?"active":""}" id="toggleApplicable">
              ${t.onlyApplicable?"Showing Applicable Only":"Showing All Commander Modifiers"}
            </button>
          </div>
          <div class="cc-mod-presets" role="group" aria-label="Build presets">
            ${ss.map(n=>`
              <button type="button" class="cc-btn cc-preset-btn ${e===n.id?"active":""}" data-preset="${o(n.id)}" title="${o(n.title)}">
                ${o(n.label)}
              </button>
            `).join("")}
          </div>
        </div>
        <div class="cc-mod-jumps" aria-label="Jump to modifier category">${g.join("")}</div>
        ${c||'<div class="cc-empty-msg">No modifiers match this unit.</div>'}
      `}function ne(){const p=Array.isArray(r.formulas)?r.formulas:[];if(!p.length){Re.hidden=!0;return}Re.hidden=!1,Re.innerHTML=`
        <div class="cc-guide-hd">
          <h2>Stat Formulas</h2>
          <span class="cc-pill neutral">${p.length} Systems</span>
        </div>
        <div class="cc-guide-grid">
          ${p.map(l=>`
            <article class="cc-gcard" id="formula-${o(l.id)}">
              <div class="cc-gcard-top">
                <h3>${o(l.title)}</h3>
              </div>
              <div class="cc-gcard-eq">${o(l.equation)}</div>
              ${l.catch?`<div class="cc-gcard-catch">${o(l.catch)}</div>`:""}
              ${l.example?`<div class="cc-gcard-ex"><b>Example:</b> ${o(l.example)}</div>`:""}
              ${l.detail?`
                <details class="cc-gcard-tech">
                  <summary>▸ Engine detail</summary>
                  <p>${o(l.detail)}</p>
                </details>
              `:""}
            </article>
          `).join("")}
        </div>
      `}function Z(){const p=T(t.cmdId),l=I(p,t.unitKey);t.unitKey=l.key,le.href=`#commander/${p.id}`,le.textContent=`${p.name} Profile →`,Qe(r,p,l,t.activeMods),He(),Ue(p,l),ue(p,l),Oe(p,l),Ce(),te()}function Ie(p){const l=d.querySelector("#"+CSS.escape(p))||document.getElementById(p);l&&l.scrollIntoView({behavior:still()?"auto":"smooth",block:"start"})}d.addEventListener("click",p=>{const l=p.target,b=l.closest("[data-cmd]");if(b){t.cmdId=b.getAttribute("data-cmd");const a=T(t.cmdId);t.unitKey=a.units[0]?a.units[0].key:null,t.activePreset="",Z();return}const g=l.closest("[data-pick-unit]");if(g){t.unitKey=g.getAttribute("data-pick-unit"),t.activePreset="",Z();return}const c=l.closest("[data-jump-target]");if(c){Ie(c.getAttribute("data-jump-target"));return}if(l.closest("#copyBuildLinkBtn")){const a=T(t.cmdId),m=I(a,t.unitKey);_e(Ze(r,a,m,t.activeMods),ge,"Copy Build Link");return}if(l.closest("#copyDiscordBtn")){const a=T(t.cmdId),m=I(a,t.unitKey),x=_(r,t.activeMods,a,m);_e(ls(r,a,m,x,t.activeMods),ve,"Copy Discord Summary");return}if(l.closest("#compareToggleBtn")){t.compareOpen=!t.compareOpen;const a=T(t.cmdId),m=I(a,t.unitKey);if(t.compareOpen&&!t.snapA){t.snapA={cmdId:a.id,unitKey:m.key,activeMods:{...t.activeMods}};const x=a.units.find(S=>S.key!==m.key)||m;t.pickB={cmdId:a.id,unitKey:x.key,preset:"base"}}Q(a,m,_(r,t.activeMods,a,m)),te();return}if(l.closest("#cmpCloseBtn")){t.compareOpen=!1;const a=T(t.cmdId),m=I(a,t.unitKey);Q(a,m,_(r,t.activeMods,a,m)),te();return}if(l.closest("#cmpPinABtn")){const a=T(t.cmdId),m=I(a,t.unitKey);t.snapA={cmdId:a.id,unitKey:m.key,activeMods:{...t.activeMods}},Q(a,m,_(r,t.activeMods,a,m));return}if(l.closest("#cmpSwapBtn")){const a=T(t.cmdId),m=I(a,t.unitKey);if(!t.snapA)return;if(t.compareMode==="live"){const x={cmdId:a.id,unitKey:m.key,activeMods:{...t.activeMods}};t.cmdId=t.snapA.cmdId,t.unitKey=t.snapA.unitKey,t.activeMods={...t.snapA.activeMods},t.activePreset="",t.snapA=x,Z()}else{const x=T(t.pickB.cmdId),S=I(x,t.pickB.unitKey);let M={};t.pickB.preset==="same"?M={...t.snapA.activeMods}:t.pickB.preset==="endgame"&&(M=Fe("endgame",r,{},x,S));const H=t.snapA;t.snapA={cmdId:x.id,unitKey:S.key,activeMods:M},t.pickB={cmdId:H.cmdId,unitKey:H.unitKey,preset:"base"},Q(a,m,_(r,t.activeMods,a,m))}return}const k=l.closest("[data-cmp-mode]");if(k){t.compareMode=k.getAttribute("data-cmp-mode")==="pick"?"pick":"live";const a=T(t.cmdId),m=I(a,t.unitKey);Q(a,m,_(r,t.activeMods,a,m));return}if(l.closest("#synergyToggleBtn")){t.synergyOpen=!t.synergyOpen;const a=T(t.cmdId),m=I(a,t.unitKey);ue(a,m);return}if(l.closest("#applyTop3SynergyBtn")){const a=T(t.cmdId),m=I(a,t.unitKey),x=Ye(r,t.activeMods,a,m).slice(0,3),S=x.length>0&&x.every(M=>(t.activeMods[M.mod.id]||0)>=M.evalLv);for(const M of x)S?delete t.activeMods[M.mod.id]:t.activeMods[M.mod.id]=M.evalLv;t.activePreset="",Z();return}const e=l.closest("[data-syn-apply]");if(e){const a=e.getAttribute("data-syn-apply"),m=Math.max(1,Number(e.getAttribute("data-syn-lv")||1));(t.activeMods[a]||0)>=m?delete t.activeMods[a]:t.activeMods[a]=m,t.activePreset="",Z();return}if(l.closest("#toggleApplicable")){t.onlyApplicable=!t.onlyApplicable,Z();return}if(l.closest("#stickyResetBtn")){t.activeMods={},t.activePreset="base",Z();return}const n=l.closest("[data-preset]");if(n){const a=n.getAttribute("data-preset"),m=T(t.cmdId),x=I(m,t.unitKey);t.activeMods=Fe(a,r,t.activeMods,m,x),t.activePreset=a,Z();return}if(l.closest("#stickyMathBtn")){t.stickyMathOpen=!t.stickyMathOpen;const a=T(t.cmdId),m=I(a,t.unitKey);De(a,m,_(r,t.activeMods,a,m));return}if(l.closest("#stickyTopBtn")){pe.scrollIntoView({behavior:still()?"auto":"smooth",block:"start"});return}const v=l.closest("[data-mod-step]");if(v){const a=v.getAttribute("data-mod-step"),m=Number(v.getAttribute("data-delta")||0),x=r.modifiers.find(H=>H.id===a);if(!x)return;const S=t.activeMods[a]||0,M=Math.max(0,Math.min(x.maxLv||1,S+m));M<=0?delete t.activeMods[a]:t.activeMods[a]=M,t.activePreset="",Z()}}),d.addEventListener("change",p=>{const l=p.target;if(l.id==="cmpPickCmdB"){const b=T(l.value);t.pickB.cmdId=b.id,t.pickB.unitKey=b.units[0]?b.units[0].key:null;const g=T(t.cmdId),c=I(g,t.unitKey);Q(g,c,_(r,t.activeMods,g,c));return}if(l.id==="cmpPickUnitB"){t.pickB.unitKey=l.value;const b=T(t.cmdId),g=I(b,t.unitKey);Q(b,g,_(r,t.activeMods,b,g));return}if(l.id==="cmpPickPresetB"){t.pickB.preset=l.value;const b=T(t.cmdId),g=I(b,t.unitKey);Q(b,g,_(r,t.activeMods,b,g));return}if(l.matches("[data-mod-toggle]")){const b=l.getAttribute("data-mod-toggle"),g=r.modifiers.find(c=>c.id===b);if(!g)return;if(l.checked){if(g.group)for(const c of r.modifiers)c.id!==g.id&&c.group===g.group&&delete t.activeMods[c.id];t.activeMods[b]=t.activeMods[b]||g.defaultLv||g.maxLv||1}else delete t.activeMods[b];t.activePreset="",Z()}}),d.addEventListener("input",p=>{const l=p.target;if(!l.matches("[data-mod-lv]"))return;const b=l.getAttribute("data-mod-lv"),g=Number(l.value),c=r.modifiers.find(v=>v.id===b);if(!c)return;if(g<=0)delete t.activeMods[b];else{if(c.group){for(const v of r.modifiers)if(v.id!==c.id&&v.group===c.group){delete t.activeMods[v.id];const a=V.querySelector(`[data-mcard="${CSS.escape(v.id)}"]`);if(a){a.classList.remove("on");const m=a.querySelector("[data-mod-toggle]");m&&(m.checked=!1)}}}t.activeMods[b]=g}t.activePreset="";const k=V.querySelector(`[data-mcard="${CSS.escape(b)}"]`);if(k){const v=g>0;k.classList.toggle("on",v);const a=k.querySelector("[data-mod-toggle]");a&&(a.checked=v);const m=v?g:c.defaultLv||c.maxLv||1,x=k.querySelector(`[data-mdesc="${CSS.escape(b)}"]`);if(x){const M=T(t.cmdId),H=I(M,t.unitKey),U=ee(c,M.id,H,t.activeMods),G=[c.levelReq?`Lv ${c.levelReq}`:"",c.unitLabel||"",U?"":"Other unit"].filter(Boolean).join(" · ");x.innerHTML=`${o(Ne(c,m,H))}${G?` <span class="cc-mtarget">· ${o(G)}</span>`:""}`}const S=k.querySelector(`[data-mlv-txt="${CSS.escape(b)}"]`);S&&(S.textContent=c.cat==="sector"?`${g}/${c.maxLv}`:`${c.lvLabel||"Lv"} ${m}/${c.maxLv}`)}const e=T(t.cmdId),n=I(e,t.unitKey);Qe(r,e,n,t.activeMods),ue(e,n)});const Ke=()=>te(),Ee=()=>{Ce(),te()};addEventListener("scroll",Ke,{passive:!0}),addEventListener("resize",Ee,{passive:!0}),onLeave(()=>{W&&(W.disconnect(),W=null),removeEventListener("scroll",Ke),removeEventListener("resize",Ee)}),ne(),Z()}})();
