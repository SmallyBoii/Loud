"use strict";
const $ = id => document.getElementById(id);
const root = document.documentElement;
const finishes = {
  "black-cherry":"401d26 ffe5c5 1f0f15 fa7184 ff9b6b",
  "apricot-clay":"f5ba8b 482425 532b32 ffe1a4 fc8c89",
  porcelain:"ffe9cb 542f24 173f46 a9e7c8 ff9661",
  orchid:"cbacef 341949 312344 bcf5bc ff9eb1",
  guava:"f8919c 49142e 4c1e38 ffe4b8 ff90ba",
  aubergine:"542549 ffe1c0 27192b e6acff ffb561",
  "sea-glass":"a7daca 133c40 173d49 adf5d5 ffc476",
  patina:"216961 fff2cb 112f32 90e4d6 ffac6d",
  "olive-press":"52592c fff2c1 20271b d8ea8c ffa17c"
};
const dark = matchMedia("(prefers-color-scheme: dark)");
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
for (const key of [...Object.keys(finishes),"system"]) {
  const name = key === "system" ? "Windows" : key[0].toUpperCase()+key.slice(1).replace("-", " ");
  $("finish").add(new Option(name,key));
}
function text(id, value) {
  const el = $(id);
  if (el.textContent !== value) el.textContent = value;
}
function finish(key) {
  $("finish").value = key;
  text("finishName",$("finish").selectedOptions[0].textContent);
  const theme = key === "system" ? (dark.matches ? "black-cherry" : "porcelain") : key;
  if (root.dataset.theme === theme) return;
  root.dataset.theme = theme;
  const colors = finishes[theme].split(" ");
  ["body","ink","glass","signal","peak"].forEach((name,i) => root.style.setProperty("--"+name,"#"+colors[i]));
}
function size() {
  root.style.setProperty("--zoom",Math.min(innerWidth/1040,innerHeight/650));
}
size();
addEventListener("resize",size);
dark.onchange = () => finish($("finish").value);

let api, state, lastDevices, lastFinish, timer, drag, pendingGain;
let busy = false;
const commands = [];
const gain = $("gain");
for (let db = +gain.min; db <= +gain.max; db++) {
  const major = db%6 === 0;
  const angle = db*5;
  const tick = document.createElementNS($("ticks").namespaceURI,"path");
  tick.dataset.db = db;
  tick.setAttribute("transform","rotate("+angle+")");
  tick.setAttribute("d","M0 -108v"+(major ? 11 : 6));
  tick.setAttribute("stroke","currentColor");
  tick.setAttribute("stroke-width",major ? 3 : 1.4);
  $("ticks").append(tick);
  if (major) {
    const label = document.createElementNS(tick.namespaceURI,"text");
    const radians = angle*Math.PI/180;
    label.setAttribute("x",125*Math.sin(radians));
    label.setAttribute("y",5-125*Math.cos(radians));
    label.setAttribute("fill","currentColor");
    label.dataset.db = db;
    label.textContent = db>0 ? "+"+db : db;
    $("ticks").append(label);
  }
}
const prefs = $("prefs");
const tape = $("tape");
const historyView = $("history");
const wantHistory = () => !historyView.hidden;
function meter(prefix,peak) {
  const db = peak>0 ? 20*Math.log10(peak) : -Infinity;
  const label = db < -80 ? "\u2212\u221e" : db.toFixed(1).replace("-","\u2212");
  text(prefix+"Num",label+" dB");
  $(prefix+"Bar").style.width = Math.min(100,Math.max(0,100+db*100/48))+"%";
}
function draw(wave) {
  const canvas = $("wave"), ctx = canvas.getContext("2d");
  const w = canvas.width, h = canvas.height, step = w/220;
  const palette = root.style;
  ctx.clearRect(0,0,w,h);
  ctx.fillStyle = palette.getPropertyValue("--signal");
  ctx.globalAlpha = .4;
  ctx.fillRect(0,h/2,w,2);
  ctx.globalAlpha = 1;
  for (let i=0;i<wave.length;i++) {
    const [level,held] = wave[i];
    const x = (220-wave.length+i)*step, bar = Math.max(2,level*h);
    ctx.fillRect(x,(h-bar)/2,step-1,bar);
    if (held) {
      ctx.fillStyle = palette.getPropertyValue("--peak");
      ctx.fillRect(x,0,step-1,8);
      ctx.fillRect(x,(h-bar)/2,step-1,Math.min(bar,12));
      ctx.fillStyle = palette.getPropertyValue("--signal");
    }
  }
}
function flip() {
  historyView.hidden = !historyView.hidden;
  tape.querySelector(".tape").hidden = wantHistory();
  tape.setAttribute("aria-pressed",String(wantHistory()));
  tape.title = wantHistory() ? "Show cassette" : "Show six-second waveform";
  tape.setAttribute("aria-label",tape.title);
  if (wantHistory()) draw(state?.wave || []);
  refresh();
}
function sourceOptions(s) {
  const options = s.sources.map(o => new Option(o.name,o.id,false,o.id===s.source));
  if (!s.source) {
    const label = s.source_state==="missing" ? s.source_name.split(" (")[0]+" (not connected)" :
      s.sources.length ? "Choose\u2026" : "No second output";
    const placeholder = new Option(label,"",true,true);
    placeholder.disabled = true;
    options.unshift(placeholder);
  }
  return options;
}
function devices(s) {
  const signature = JSON.stringify([s.source,s.source_name,s.source_state,s.sources,s.source_locked,s.plays_on]);
  if (signature === lastDevices) return;
  lastDevices = signature;
  const name = s.source ? s.source_name :
    s.source_state==="missing" ? (s.source_name.split(" (")[0])+" (not connected)" :
    s.sources.length ? "Choose\u2026" : "No second output";
  text("source",s.source ? name.split(" (")[0] : name);
  $("source").title = s.source ? name : s.source_name || name;
  text("plays",s.plays_on.split(" (")[0] || s.plays_on);
  $("plays").title = s.plays_on;
  $("source").classList.toggle("ask",!s.source);
  for (const input of [$("inputs"),$("silentPick")]) {
    input.replaceChildren(...sourceOptions(s));
    input.disabled = s.source_locked || !s.sources.length;
    input.title = s.source_locked ? "Stop Reelgain to change the silent input" : "Choose silent input";
  }
  $("inputs").hidden = $("choose").hidden = $("inputs").disabled;
  text("listening",s.plays_on);
  text("after",s.afterwards);
}
function displayGain(db) {
  if (gain.valueAsNumber === db && gain.hasAttribute("aria-valuetext") &&
      gain.getAttribute("aria-valuetext") === db+" decibels") return;
  gain.value = db;
  root.style.setProperty("--angle",db*5+"deg");
  $("num").classList.toggle("wide",Math.abs(db)>=10);
  for (const tick of $("ticks").children) {
    const n = Number(tick.dataset.db);
    tick.style.color = n>=Math.min(0,db) && n<=Math.max(0,db) ? "var(--scale)" : "";
  }
  text("num",(db>0?"+":"")+db.toFixed(1).replace("-","\u2212"));
  gain.setAttribute("aria-valuetext",db+" decibels");
}
function render(s) {
  state = s;
  if (lastFinish !== s.finish) finish(lastFinish=s.finish);
  text("headline",s.headline);
  $("status").title = s.pill;
  $("status").classList.toggle("warn",s.pill_level==="warn" || s.pill_level==="bad");
  $("status").querySelector("i").classList.toggle("lit",s.phase==="boosting");
  const go = $("go");
  go.disabled = false;
  go.classList.toggle("on",s.want_running);
  const action = s.want_running ? "Stop" : "Start";
  if (go.querySelector("span").textContent !== action) go.querySelector("span").textContent = action;
  $("dense").setAttribute("aria-pressed",String(s.dense));
  $("loudest").setAttribute("aria-pressed",String(s.max));
  $("excl").setAttribute("aria-pressed",String(s.exclusive));
  $("startup").disabled = !s.startup_available;
  $("startup").checked = s.startup_on;
  if ($("motion").value !== s.motion) $("motion").value = s.motion;
  if (!drag && pendingGain === undefined) displayGain(s.gain_db);
  devices(s);
  text("state",s.headline);
  text("detail",s.pill);
  $("cable").hidden = s.phase !== "needs_device";
  $("volumeRow").hidden = s.volume === null;
  text("outputLabel",s.volume !== null && s.volume < .995 ?
    "LISTENING ON / "+Math.round(100*s.volume)+"%" : "LISTENING ON");
  text("volume","Windows volume " + Math.round(100*s.volume) + "%");
  $("max").hidden = s.volume === null || s.volume >= .995;
  const animate = s.motion==="on" || (s.motion==="system" && !reduced.matches);
  tape.classList.toggle("playing",animate && s.phase==="boosting" && s.in_peak>0.0001 &&
    !wantHistory() && !document.hidden);
  meter("in",s.in_peak);
  meter("out",s.out_peak);
  text("red",(s.reduction>=.05?"\u2212":"")+s.reduction.toFixed(1)+" dB");
  if (wantHistory()) draw(s.wave);
}

// One in-flight bridge call. A fast drag only queues its newest value.
function command(method,...args) {
  commands.push([method,args]);
  refresh();
}
async function refresh() {
  if (!api || busy) return;
  clearTimeout(timer);
  busy = true;
  try {
    let result;
    while (commands.length || pendingGain !== undefined) {
      if (commands.length) {
        const [method,args] = commands.shift();
        result = await api[method](...args);
      } else {
        const db = pendingGain;
        pendingGain = undefined;
        await api.set_gain(db);
        result = null;
      }
    }
    const s = result?.phase ? result : await api.snapshot(wantHistory());
    if (s && !commands.length && pendingGain === undefined) {
      render(s);
      if (s.phase==="needs_device" && openOnError && !prefs.open) prefs.showModal();
      openOnError = false;
    }
  } catch (error) {
    text("headline","Reconnecting controls");
    console.error(error);
  } finally {
    busy = false;
    timer = setTimeout(refresh,commands.length || pendingGain !== undefined ? 0 :
      document.hidden ? 1000 : state?.running ? 66 : 350);
  }
}
function change(db) {
  pendingGain = Math.min(24,Math.max(-24,Math.round(db*2)/2));
  displayGain(pendingGain);
  refresh();
}
let openOnError = false;
function wire() {
  api = window.pywebview.api;
  $("go").onclick = () => {
    $("go").disabled = true;
    openOnError = !state.want_running;
    command(openOnError ? "start" : "stop");
  };
  $("finish").onchange = e => {
    finish(e.target.value);
    lastFinish = null;
    command("set_finish",e.target.value);
  };
  for (const id of ["inputs","silentPick"]) $(id).onchange = e => command("set_source",e.target.value);
  for (const [id,method] of [["dense","set_dense"],["loudest","set_max"],["excl","set_exclusive"]]) {
    $(id).onclick = () => {
      const on = $(id).getAttribute("aria-pressed") !== "true";
      $(id).setAttribute("aria-pressed",String(on));
      command(method,on);
    };
  }
  $("startup").onchange = e => command("set_startup",e.target.checked);
  $("motion").onchange = e => command("set_motion",e.target.value);
  $("max").onclick = () => command("max_volume");
  $("cable").onclick = () => command("open_cable_page");
  for (const id of ["settings","status","output"]) $(id).onclick = () => prefs.showModal();
  $("close").onclick = () => prefs.close();
  tape.onclick = flip;
  tape.onkeydown = e => {
    if (e.key==="Enter" || e.key===" ") { e.preventDefault(); flip(); }
  };
  $("reset").onclick = gain.ondblclick = () => change(0);
  gain.oninput = () => change(gain.valueAsNumber);
  gain.onpointerdown = e => {
    if (e.button!==0 || !e.isPrimary) return;
    e.preventDefault();
    gain.focus();
    gain.setPointerCapture(e.pointerId);
    drag = {y:e.clientY,db:gain.valueAsNumber,id:e.pointerId};
  };
  gain.onpointermove = e => {
    if (drag && drag.id===e.pointerId) change(drag.db+(drag.y-e.clientY)/5);
  };
  gain.onlostpointercapture = () => { drag = null; };
  gain.onwheel = e => {
    e.preventDefault();
    if (e.deltaY) change(gain.valueAsNumber-Math.sign(e.deltaY)*0.5);
  };
  document.addEventListener("visibilitychange",refresh);
  refresh();
}
if (window.pywebview?.api) wire();
else addEventListener("pywebviewready",wire,{once:true});
