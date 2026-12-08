/* Website assistant orb.
   Add to any website, just before </body>:
     <script src="https://YOUR-ASSISTANT-SERVER/widget.js" defer></script>
   Visitors see only a glowing glass sphere. Inside it float soft dots, one per page of the
   website, joined by the site's own links. Click it: it says the greeting, listens through
   the visitor's microphone, and speaks the answer through their speakers.
   When a question is asked the sphere opens into a full-page galaxy of the site with a
   message board on the side, and the dot of the page that holds the answer lights up and
   the view flies to it, as in the Knowledge Galaxy. Each website read has its own colour
   (the site with most pages ice blue, the next a deeper blue, the next warm gold, then rose and teal);
   uploaded files are lavender. When several pages answer, the view zooms to fit them and
   their links light up with signals running out from the answering pages. If the browser has no speech
   recognition (e.g. Firefox), a small text box is shown instead.
   Where the orb sits: add data-position="bottom-center" (or "bottom-left"; the default is
   bottom-right) to the script tag, e.g. to keep it clear of a chat or WhatsApp button.
   Orb size: data-size="140" (pixels, 60 to 220; the default is 120, 100 on small phones).
   In the page instead of floating: add data-mount="#some-id" (any CSS selector) and the orb sits inside
   that element, centred, as part of the page. Nothing opens by itself there: a tap on the orb opens the
   full-page view at once (the galaxy and the message board), she greets and listens, and closing it puts
   the orb back in the page. If nothing on the page matches, the orb floats as usual. No element above it
   may use a CSS transform, filter or its own stacking order, or the full-page view is cut to that element
   or sits under the page. */
(function () {
  // How long to wait after the visitor pauses before sending what they said (ms).
  var FINISH_MS = 800;
  if (window.__webAssistantOrb) return;
  window.__webAssistantOrb = true;

  var script = document.currentScript || document.querySelector('script[src*="widget.js"]');
  var API = (script && script.getAttribute("data-api")) || (script ? new URL(script.src).origin : "");
  var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  var synth = window.speechSynthesis;
  var MUTED = /[?&]mute=1(&|$)/.test(window.location.search);   // testing: this tab never speaks
  var STOP_WORDS = /^(stop|wait|cancel|hold on|pause|quiet|enough)$/;
  // Listen for "stop"/"wait" while speaking only where the mic won't change the audio (desktop).
  // Listening while the orb speaks lets "stop" cut it off, but on some Windows PCs it leaves
  // Chrome's microphone silent afterwards. Off unless the site asks for it with data-barge-in="1".
  var BARGE_IN = !!(script && script.getAttribute("data-barge-in") === "1");
  var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var cfgLoaded = false;
  var cfg = { name: "Assistant", greeting: "How may I help you?", appointment_text: "", appointment_url: "" };
  var history = [], open = false, full = false, state = "idle", recog = null, convo = 0;

  var host = document.createElement("div");
  var POS = ((script && script.getAttribute("data-position")) || "bottom-right").toLowerCase();
  var HOST_SMALL = "position:fixed;bottom:24px;z-index:2147483000;pointer-events:none;" + (
    POS === "bottom-center" || POS === "center" ? "left:50%;transform:translateX(-50%);" :
    POS === "bottom-left" ? "left:24px;" : "right:24px;");
  var HOST_FULL = "position:fixed;inset:0;z-index:2147483000;";
  // In the page (data-mount): a normal block inside the named element, not pinned to the screen.
  var MOUNT = (script && script.getAttribute("data-mount")) || "", INPAGE = false, mountEl = null, mountMinH = "";
  var HOST_IN_PAGE = "position:relative;display:block;width:100%;pointer-events:none;";
  host.style.cssText = HOST_SMALL;
  // Orb size in pixels: 120 by default (100 on small phones); data-size="140" on the script tag changes it.
  var ORB = parseInt(script && script.getAttribute("data-size"), 10);
  if (!(ORB >= 60 && ORB <= 220)) ORB = window.innerWidth < 480 ? 100 : 120;
  var root = host.attachShadow({ mode: "open" });
  root.innerHTML = '\
<style>\
:host{all:initial}\
*{box-sizing:border-box;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}\
.orb{position:relative;width:' + ORB + 'px;height:' + ORB + 'px;border-radius:50%;cursor:pointer;display:block;margin-left:auto;padding:0;\
overflow:hidden;border:1px solid rgba(125,211,252,.75);\
background:radial-gradient(circle at 50% 50%,rgba(4,12,32,.78) 0,rgba(6,24,56,.82) 58%,rgba(14,116,184,.7) 100%);\
-webkit-backdrop-filter:blur(2px);backdrop-filter:blur(2px);\
box-shadow:0 0 22px 6px rgba(56,189,248,.65),inset 0 0 18px rgba(56,189,248,.45);\
animation:float 4s ease-in-out infinite,breathe 3s ease-in-out infinite;transition:transform .2s}\
.orb canvas{position:absolute;inset:0;width:100%;height:100%;display:block}\
.orb::after{content:"";position:absolute;inset:0;border-radius:50%;pointer-events:none;\
background:radial-gradient(circle at 32% 26%,rgba(255,255,255,.75) 0,rgba(255,255,255,.18) 13%,transparent 26%),\
radial-gradient(circle at 70% 82%,rgba(186,230,253,.25) 0,transparent 30%)}\
.orb:hover{transform:scale(1.07)}\
.orb:focus-visible{outline:3px solid #fff;outline-offset:3px}\
.listening .orb{animation:pulse 1.1s ease-in-out infinite;box-shadow:0 0 30px 10px rgba(34,211,238,.6),inset 0 0 20px rgba(34,211,238,.45)}\
.speaking .orb{animation:glow .5s ease-in-out infinite alternate}\
@keyframes float{50%{transform:translateY(-5px)}}\
@keyframes breathe{50%{box-shadow:0 0 32px 10px rgba(56,189,248,.8),inset 0 0 22px rgba(56,189,248,.55)}}\
@keyframes pulse{50%{transform:scale(1.1)}}\
@keyframes glow{to{box-shadow:0 0 38px 14px rgba(56,189,248,.75),inset 0 0 24px rgba(125,211,252,.55)}}\
.stage{display:none;position:absolute;inset:0;background:radial-gradient(ellipse at 40% 45%,#071022 0,#02040b 50%,#000 100%);\
animation:fadein .45s ease-out}\
.stage canvas{position:absolute;inset:0;width:100%;height:100%;display:block;touch-action:none;cursor:grab}\
.stage canvas:active{cursor:grabbing}\
.full .stage{display:block}\
.full .orb{display:none}\
.center .orb{margin:0 auto}.center .panel{margin-left:auto;margin-right:auto}\
.inpage:not(.full){display:flex;flex-direction:column;align-items:center}\
.inpage:not(.full) .panel{display:none}\
@keyframes fadein{from{opacity:0;transform:scale(.96)}}\
.tip{position:absolute;pointer-events:none;transform:translate(-50%,14px);color:#e0f2fe;font-size:13px;\
background:rgba(2,6,23,.75);border:1px solid rgba(125,211,252,.35);padding:3px 8px;border-radius:8px;white-space:nowrap;display:none}\
.hint{position:absolute;left:18px;bottom:14px;color:rgba(186,230,253,.55);font-size:12px}\
.key{position:absolute;left:18px;bottom:36px;display:flex;flex-direction:column;gap:3px;font-size:12px;color:rgba(224,242,254,.7);pointer-events:none}\
.key span{display:flex;align-items:center;gap:7px}.key i{width:8px;height:8px;border-radius:50%;display:inline-block}\
@media (max-width:700px){.key{display:none}}\
.info{display:none;position:absolute;left:64px;top:16px;width:min(320px,calc(100vw - 80px));max-height:calc(100% - 120px);overflow-y:auto;\
background:rgba(2,6,23,.72);-webkit-backdrop-filter:blur(3px);backdrop-filter:blur(3px);border:1px solid rgba(125,211,252,.35);\
border-radius:14px;padding:11px 13px 12px;color:#e0f2fe;font-size:13px;line-height:1.4;box-shadow:0 8px 30px rgba(0,0,0,.35);animation:fadein .35s ease-out}\
.info.on{display:block}\
.info .k{display:flex;align-items:center;gap:7px;font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:rgba(186,230,253,.75);padding-right:26px}\
.info .k i{width:9px;height:9px;border-radius:50%;flex:none;box-shadow:0 0 8px currentColor}\
.info .t{font-size:15px;font-weight:600;color:#f8fafc;margin:5px 0 3px}\
.info .s{color:rgba(186,230,253,.7);font-size:12px}\
.info .go{display:inline-block;margin-top:7px;color:#7dd3fc;text-decoration:none;font-weight:600}.info .go:hover{text-decoration:underline}\
.info .n{margin-top:9px;font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:rgba(186,230,253,.6)}\
.info .chips{margin-top:5px}.info .p{margin-top:8px}\
.info .ix{position:absolute;right:8px;top:8px;width:24px;height:24px;border-radius:50%;border:1px solid rgba(226,232,240,.3);\
background:transparent;color:#e0f2fe;font-size:15px;line-height:1;cursor:pointer;padding:0}\
@media (max-width:700px){.info{left:60px;right:10px;top:10px;width:auto;max-height:24%;font-size:12px;padding:8px 10px}\
.info .t{font-size:14px;margin:3px 0 1px}.info .n,.info .chips,.info .d{display:none}}\
.shut{position:absolute;left:14px;top:14px;width:38px;height:38px;border-radius:50%;border:1px solid rgba(125,211,252,.4);\
background:rgba(2,6,23,.6);color:#e0f2fe;font-size:20px;cursor:pointer;line-height:1}\
.panel{display:none;width:clamp(320px,40vw,620px);height:clamp(318px,calc(42vh + 38px),600px);margin-bottom:12px;flex-direction:column;\
background:rgba(15,23,42,.5);-webkit-backdrop-filter:blur(2px) saturate(1.1);backdrop-filter:blur(2px) saturate(1.1);\
border:1px solid rgba(125,211,252,.28);color:#f1f5f9;border-radius:18px;padding:14px 14px 10px;\
box-shadow:0 12px 40px rgba(0,0,0,.28);font-size:15px;line-height:1.45;text-shadow:0 1px 2px rgba(2,6,23,.55)}\
.open .panel{display:flex}\
.log{cursor:pointer}\
.full .panel{position:absolute;right:16px;top:16px;bottom:16px;width:clamp(320px,40vw,600px);height:auto;margin:0}\
@media (max-width:700px){.panel{width:calc(100vw - 48px);height:calc(42vh + 38px)}.center .panel{width:calc(100vw - 24px)}\
.full .panel{left:12px;right:12px;top:auto;bottom:12px;width:auto;height:calc(44% + 38px)}.hint{display:none}}\
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;font-weight:600}\
.x{width:32px;height:32px;flex:none;border-radius:50%;border:1px solid rgba(226,232,240,.45);background:rgba(2,6,23,.45);\
color:#f1f5f9;font-size:20px;cursor:pointer;line-height:1;padding:0}\
.x:hover{background:rgba(2,6,23,.75)}.x:focus-visible{outline:2px solid #fff;outline-offset:2px}\
.log{flex:1;min-height:0;overflow-y:auto;display:flex;flex-direction:column;gap:8px}\
.m{padding:8px 11px;border-radius:12px;max-width:90%;white-space:pre-wrap;word-wrap:break-word}\
.a{background:rgba(30,41,59,.62);align-self:flex-start}.q{background:rgba(37,99,235,.82);color:#fff;align-self:flex-end}\
.chips{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px}\
.chip{border:1px solid rgba(125,211,252,.45);background:rgba(14,165,233,.12);color:#bae6fd;border-radius:999px;\
padding:3px 9px;font-size:12px;cursor:pointer}\
.status{font-size:12px;color:#cbd5e1;min-height:18px;margin-top:8px}\
.appt{margin-top:8px;padding:10px 12px;border-radius:14px;background:rgba(2,6,23,.55);border:1px solid rgba(74,222,128,.45);white-space:normal}\
.appt-t{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#bbf7d0;font-weight:600}\
.appt-n{font-size:20px;font-weight:700;color:#fff;margin:2px 0 1px;letter-spacing:.02em}\
.appt-s{font-size:13px;color:#cbd5e1}\
.appt-b{display:flex;gap:8px;margin-top:9px;flex-wrap:wrap}\
.appt-b a{flex:1 1 110px;display:flex;align-items:center;justify-content:center;gap:6px;padding:9px 12px;border-radius:999px;\
font-weight:700;font-size:15px;text-decoration:none;text-shadow:none;min-height:24px}\
.appt-b svg{width:18px;height:18px;flex:none}\
.appt-col{flex-direction:column}.appt-col a{flex:none}.m.wide{max-width:100%;align-self:stretch}\
@media (max-width:480px){.appt-web{font-size:14px;padding:9px 10px}}\
.appt-web{background:rgba(255,255,255,.94);color:#0f172a}\
.appt-call{background:#2563eb;color:#fff}.appt-wa{background:#25d366;color:#05230f}\
.appt-b a:hover{filter:brightness(1.08)}.appt-b a:focus-visible{outline:2px solid #fff;outline-offset:2px}\
.book{display:inline-block;margin-top:6px;background:#22c55e;color:#04210f;font-weight:600;padding:7px 12px;\
border-radius:999px;text-decoration:none}\
form{display:flex;gap:6px;margin-top:6px}\
input{flex:1;border-radius:10px;border:1px solid rgba(148,163,184,.45);background:rgba(15,23,42,.55);color:#e2e8f0;padding:8px 10px;font-size:15px}\
.send{border:0;border-radius:10px;background:#2563eb;color:#fff;padding:0 12px;cursor:pointer}\
.mic{border:0;background:rgba(30,41,59,.62);color:#e2e8f0;border-radius:10px;padding:6px 10px;cursor:pointer;margin-top:6px;align-self:flex-start}\
.wrap>*{pointer-events:auto}\
.label{display:flex;flex-direction:column;align-items:flex-end;margin:0 8px 8px 0;color:#fff;pointer-events:none;\
text-shadow:0 1px 2px rgba(0,0,0,.8),0 0 12px rgba(2,6,23,.6);-webkit-font-smoothing:antialiased}\
.l1{font:italic 15px/1.25 Georgia,"Times New Roman",serif;letter-spacing:.01em}\
.l2{font:600 11px/1.4 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;letter-spacing:.16em;text-transform:uppercase;opacity:.85;margin-top:2px}\
.center .label{align-items:center;margin-right:0}\
.open .label,.full .label{display:none}\
.waiting .panel{cursor:pointer;transition:box-shadow .25s,border-color .25s}\
.waiting .panel:hover,.waiting.hover .panel{border-color:rgba(125,211,252,.75);box-shadow:0 0 0 1px rgba(125,211,252,.35),0 0 28px 4px rgba(56,189,248,.45)}\
.waiting .orb{animation:float 4s ease-in-out infinite,invite 1.6s ease-in-out infinite}\
.waiting .status{color:#e0f2fe;font-weight:600}\
@keyframes invite{50%{box-shadow:0 0 40px 14px rgba(56,189,248,.85),inset 0 0 24px rgba(125,211,252,.6)}}\
@media (max-width:480px){.l1{font-size:14px}}\
</style>\
<div class="wrap">\
  <div class="stage"><canvas class="big"></canvas><div class="tip"></div>\
    <button class="shut" aria-label="Close">×</button><div class="info" aria-live="polite"></div><div class="key"></div><div class="hint">Drag to turn · scroll to fly · tap a dot or a planet</div></div>\
  <div class="panel" role="dialog" aria-label="Website assistant">\
    <div class="top"><span class="title"></span><button class="x" aria-label="Close" title="Close (the orb stays)">×</button></div>\
    <div class="log" aria-live="polite"></div>\
    <div class="status"></div>\
    <button class="mic" type="button">🎤 Tap to speak</button>\
    <form><input placeholder="Type your question…" aria-label="Your question"><button class="send">Ask</button></form>\
  </div>\
  <div class="label" aria-hidden="true"><span class="l1"></span><span class="l2">AI assistant</span></div>\
  <button class="orb" aria-label="Ask our AI assistant"><canvas class="mini"></canvas></button>\
</div>';

  var $ = function (s) { return root.querySelector(s); };
  var wrap = $(".wrap"), log = $(".log"), statusEl = $(".status"), micBtn = $(".mic"), form = $("form"), input = $("input");
  var tip = $(".tip");
  if (!SR) wrap.classList.add("typing");
  if (POS === "bottom-center" || POS === "center") wrap.classList.add("center");
  // The label above the orb; data-label="off" on the script tag hides it.
  if (script && script.getAttribute("data-label") === "off") $(".label").style.display = "none";
  $(".l1").textContent = "Ask me anything " + (wrap.classList.contains("center") ? "\u2193" : "\u2198");
  micBtn.style.display = SR ? "inline-block" : "none";

  /* ------------------------------------------------------------ the galaxy of the site */
  // byId and adj are keyed by ids the server sends: plain maps with no inherited names ("__proto__", "constructor")
  var G = { nodes: [], links: [], byId: Object.create(null), adj: Object.create(null) };
  // One colour per website, from most pages to fewest (the server sends them in that order):
  // ice blue (as before), a deeper blue, warm gold, then rose and teal. Uploaded files: lavender.
  var SITE_COLOURS = ["186,230,253", "96,165,250", "252,211,77", "251,164,175", "94,234,212"];
  var FILE_COLOUR = "196,181,253";
  var SUMMARY_COLOUR = "134,239,172";   // a topic summary the clinic approved: soft green

  /* ------------------------------------------------------------ deep space behind the galaxy */
  // A quiet backdrop for the full-page galaxy only: far stars, a few faint nebulae, and some
  // very distant planets and asteroids that turn slowly on their own. Everything sits far
  // outside the notes (which fill a sphere of radius 1), stays dim, and fades further while an
  // answer is lit, so the notes stay easy to read. Scroll out to travel; tap a planet or a
  // nebula to fly to it and drag to look around it; tap empty space to come back.
  function rng(seed) {   // small seeded random, so space looks the same on every visit
    return function () {
      seed |= 0; seed = seed + 0x6D2B79F5 | 0;
      var t = Math.imul(seed ^ seed >>> 15, 1 | seed);
      t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
      return ((t ^ t >>> 14) >>> 0) / 4294967296;
    };
  }
  function canvasOf(w, h) { var c = document.createElement("canvas"); c.width = w; c.height = h; return c; }
  function unitVec(R) {
    var z = R() * 2 - 1, a = R() * 6.283, s = Math.sqrt(1 - z * z);
    return { x: s * Math.cos(a), y: s * Math.sin(a), z: z };
  }

  // a nebula as one soft picture: wisps of gas built from many faint glows along drifting
  // paths, a brighter heart, dark dust lanes cut through it and a few young stars inside
  function nebulaSprite(seed, cols, core, shape) {
    var S = 512, c = canvasOf(S, S), g = c.getContext("2d"), R = rng(seed), k, j;
    g.globalCompositeOperation = "lighter";
    for (k = 0; k < 40; k++) {
      var col = cols[k % cols.length], a = R() * 6.283;
      var x = S / 2 + (R() - 0.5) * S * 0.3, y = S / 2 + (R() - 0.5) * S * 0.3;
      for (j = 0; j < 46; j++) {
        a += (R() - 0.5) * 0.7;
        x += Math.cos(a) * S * 0.016 * (shape === "wings" ? 1.6 : 1);
        y += Math.sin(a) * S * 0.016 * (shape === "wings" ? 0.55 : 1);
        var dx = (x - S / 2) / (S * 0.47), dy = (y - S / 2) / (S * 0.47);
        var fall = 1 - Math.sqrt(dx * dx + dy * dy);
        if (fall <= 0) continue;
        var r = S * (0.012 + R() * (j % 3 ? 0.03 : 0.08)), gr = g.createRadialGradient(x, y, 0, x, y, r);
        gr.addColorStop(0, "rgba(" + col + "," + (0.07 * fall) + ")");
        gr.addColorStop(1, "rgba(" + col + ",0)");
        g.fillStyle = gr; g.fillRect(x - r, y - r, 2 * r, 2 * r);
      }
    }
    if (core) {
      var cg = g.createRadialGradient(S / 2, S / 2, 0, S / 2, S / 2, S * 0.2);
      cg.addColorStop(0, "rgba(" + core + ",.4)"); cg.addColorStop(1, "rgba(" + core + ",0)");
      g.fillStyle = cg; g.fillRect(0, 0, S, S);
    }
    g.globalCompositeOperation = "destination-out";   // dust lanes
    for (k = 0; k < 40; k++) {
      var ux = S / 2 + (R() - 0.5) * S * 0.7, uy = S / 2 + (R() - 0.5) * S * 0.7, ur = S * (0.02 + R() * 0.06);
      var dg = g.createRadialGradient(ux, uy, 0, ux, uy, ur);
      dg.addColorStop(0, "rgba(0,0,0,.35)"); dg.addColorStop(1, "rgba(0,0,0,0)");
      g.fillStyle = dg; g.fillRect(ux - ur, uy - ur, 2 * ur, 2 * ur);
    }
    g.globalCompositeOperation = "source-over";
    for (k = 0; k < 26; k++) {
      var sx = S / 2 + (R() - 0.5) * S * 0.6, sy = S / 2 + (R() - 0.5) * S * 0.6;
      g.fillStyle = "rgba(255,255,255," + (0.25 + R() * 0.5) + ")";
      g.fillRect(sx, sy, R() < 0.2 ? 2 : 1, R() < 0.2 ? 2 : 1);
    }
    return c;
  }

  // a planet's surface, unrolled: 360 degrees across, drawn twice side by side so it can wrap
  function planetTexture(seed, kind) {
    var W = 256, H = 128, c = canvasOf(W * 2, H), g = c.getContext("2d"), R = rng(seed), y, k;
    if (kind === "gas") {   // soft bands of cream, sand and rust
      var band = ["222,196,160", "196,150,110", "232,214,186", "170,120,90", "214,180,140"];
      for (y = 0; y < H; y++) {
        var b = band[Math.floor((Math.sin(y * 0.19 + R() * 0.3) + Math.sin(y * 0.07) + 2) * 1.24) % band.length];
        g.fillStyle = "rgb(" + b + ")"; g.fillRect(0, y, W, 1);
      }
      for (k = 0; k < 90; k++) {   // swirls along the bands
        var x = R() * W, yy = R() * H, w = 8 + R() * 30;
        g.fillStyle = "rgba(" + band[k % band.length] + ",.5)";
        g.beginPath(); g.ellipse(x, yy, w, 1.5 + R() * 2.5, 0, 0, 6.283); g.fill();
        g.beginPath(); g.ellipse(x - W, yy, w, 1.5, 0, 0, 6.283); g.fill();
      }
      g.fillStyle = "rgba(190,110,80,.75)";   // one great storm
      g.beginPath(); g.ellipse(W * 0.3, H * 0.62, 11, 6, 0, 0, 6.283); g.fill();
    } else if (kind === "ice") {   // pale blue with white streaks
      g.fillStyle = "rgb(110,160,200)"; g.fillRect(0, 0, W, H);
      for (k = 0; k < 160; k++) {
        g.fillStyle = R() < 0.5 ? "rgba(225,240,250,.35)" : "rgba(60,110,160,.35)";
        var ex = R() * W, ey = R() * H;
        g.beginPath(); g.ellipse(ex, ey, 6 + R() * 22, 1 + R() * 3, (R() - 0.5) * 0.3, 0, 6.283); g.fill();
        g.beginPath(); g.ellipse(ex - W, ey, 6 + R() * 22, 1 + R() * 3, 0, 0, 6.283); g.fill();
      }
      g.fillStyle = "rgba(240,248,255,.7)"; g.fillRect(0, 0, W, 9); g.fillRect(0, H - 9, W, 9);
    } else {   // rocky and rusty, with craters
      g.fillStyle = "rgb(150,92,70)"; g.fillRect(0, 0, W, H);
      for (k = 0; k < 220; k++) {
        var cx = R() * W, cy = R() * H, cr = 1 + Math.pow(R(), 3) * 12;
        g.fillStyle = R() < 0.5 ? "rgba(90,52,40,.45)" : "rgba(196,140,110,.35)";
        [cx, cx - W, cx + W].forEach(function (px) { g.beginPath(); g.arc(px, cy, cr, 0, 6.283); g.fill(); });
      }
    }
    g.drawImage(c, 0, 0, W, H, W, 0, W, H);
    return { img: c, W: W, H: H };
  }

  function makeSpace(small) {
    var R = rng(7), sp = { stars: [], nebulae: [], planets: [], rocks: [] }, i;
    var nStars = small ? 2400 : 4800;
    for (i = 0; i < nStars; i++) {   // far stars, mostly faint, a few warm or blue
      var d = unitVec(R), r = 260 + R() * 160, m = Math.pow(R(), 4.5), pick = R();
      sp.stars.push({ x: d.x * r, y: d.y * r, z: d.z * r, m: m, tw: R() * 6.283,
        col: pick < 0.12 ? "255,214,170" : pick < 0.3 ? "190,215,255" : "235,240,255" });
    }
    // five nebulae, after the reference pictures: a rose-and-amber cloud (Orion), an orange
    // shell with a blue heart (a planetary nebula), a teal-and-gold one (Eagle), and two quieter
    // ones in violet and rose so some colour is always somewhere in view; far and faint
    [[{ x: -0.55, y: -0.35, z: 0.76 }, 150, 60, ["236,72,153", "251,146,60", "192,132,252", "244,114,182"], "254,240,200", "cloud", 0.55],
     [{ x: 0.7, y: 0.2, z: -0.68 }, 170, 46, ["234,88,12", "249,115,22", "251,146,60"], "125,211,252", "wings", 0.5],
     [{ x: 0.25, y: 0.8, z: 0.55 }, 190, 70, ["45,212,191", "250,204,21", "56,189,248", "20,120,140"], "", "cloud", 0.42],
     [{ x: -0.6, y: 0.1, z: -0.8 }, 170, 80, ["99,102,241", "56,189,248", "168,85,247"], "191,219,254", "cloud", 0.4],
     [{ x: 0.92, y: -0.35, z: 0.18 }, 160, 64, ["244,114,182", "251,146,60", "190,24,93"], "", "cloud", 0.4]
    ].forEach(function (n, k) {
      sp.nebulae.push({ x: n[0].x * n[1], y: n[0].y * n[1], z: n[0].z * n[1], rad: n[2], a: n[6],
        img: nebulaSprite(11 + k * 7, n[3], n[4], n[5]), fly: n[2] * 1.6 });
    });
    // distant planets: a ringed gas giant, a small ice world and a rusty rock
    [[{ x: -0.82, y: 0.22, z: 0.52 }, 58, 2.4, "gas", 1, 0.00006],
     [{ x: 0.66, y: -0.34, z: -0.66 }, 44, 0.8, "ice", 0, 0.00011],
     [{ x: 0.35, y: 0.5, z: 0.8 }, 70, 1.4, "rock", 0, 0.00008]
    ].forEach(function (p, k) {
      var len = Math.sqrt(p[0].x * p[0].x + p[0].y * p[0].y + p[0].z * p[0].z);
      sp.planets.push({ x: p[0].x / len * p[1], y: p[0].y / len * p[1], z: p[0].z / len * p[1], rad: p[2],
        tex: planetTexture(21 + k, p[3]), ring: p[4], spin: p[5], phase: R(), tilt: -0.35 + R() * 0.2, fly: p[2] * 4 });
    });
    // asteroids: a loose belt beyond the gas giant, and a few strays
    var belt = sp.planets[0];
    for (i = 0; i < (small ? 40 : 70); i++) {
      var ang = R() * 6.283, br = 7 + R() * 3;
      addRock(belt.x + Math.cos(ang) * br, belt.y + (R() - 0.5) * 1.2, belt.z + Math.sin(ang) * br, 0.05 + Math.pow(R(), 2) * 0.22);
    }
    for (i = 0; i < 16; i++) {
      var dd = unitVec(R), rr = 14 + R() * 26;
      addRock(dd.x * rr, dd.y * rr, dd.z * rr, 0.05 + R() * 0.14);
    }
    function addRock(x, y, z, size) {
      var n = 7 + Math.floor(R() * 5), pts = [];
      for (var j = 0; j < n; j++) pts.push([Math.cos(j / n * 6.283), Math.sin(j / n * 6.283), 0.6 + R() * 0.45]);
      var tone = 90 + Math.floor(R() * 50);
      sp.rocks.push({ x: x, y: y, z: z, size: size, pts: pts, ang: R() * 6.283, spin: (R() - 0.5) * 0.0012,
        col: tone + "," + Math.floor(tone * 0.9) + "," + Math.floor(tone * 0.82), fly: Math.max(0.8, size * 10) });
    }
    return sp;
  }
  function colourOf(o) {
    if (o.group === "files") return FILE_COLOUR;
    if (o.group === "summary") return SUMMARY_COLOUR;
    return SITE_COLOURS[(o.si || 0) % SITE_COLOURS.length];
  }
  function brighter(c) {   // the same colour, closer to white, for a dot that answered
    return c.split(",").map(function (v) { return Math.round(+v + (255 - v) * 0.55); }).join(",");
  }

  function setGraph(data) {
    var nodes = (data && data.nodes) || [], links = (data && data.links) || [];
    if (!nodes.length) {   // nothing indexed yet: a quiet placeholder constellation
      for (var i = 0; i < 36; i++) nodes.push({ id: -1 - i, label: "", group: "website" });
      links = [];
    }
    G = { nodes: [], links: [], byId: Object.create(null), adj: Object.create(null) };
    var sites = ((data && data.sites) || []).slice();
    nodes.forEach(function (n) { if (n.site && sites.indexOf(n.site) < 0) sites.push(n.site); });
    nodes.forEach(function (n) {
      var o = { id: n.id, label: n.label || "", group: n.group, deg: 0, i: G.nodes.length, site: n.site || "",
                url: /^https?:\/\//i.test(n.url || "") ? n.url : "",
                si: Math.max(0, sites.indexOf(n.site || "")) };
      o.col = colourOf(o);
      G.nodes.push(o); G.byId[o.id] = o; G.adj[o.id] = [];
    });
    links.forEach(function (l) {
      var a = G.byId[l.source], b = G.byId[l.target];
      if (!a || !b) return;
      G.links.push([a, b]); a.deg++; b.deg++;
      G.adj[a.id].push(b.id); G.adj[b.id].push(a.id);
    });
    if (!links.length && nodes[0] && nodes[0].id < 0) placeholderLinks();
    layout();
    showKey(sites, nodes.some(function (n) { return n.group === "files"; }),
            nodes.some(function (n) { return n.group === "summary"; }));
  }

  function showKey(sites, files, summaries) {   // a small colour key in the full-page galaxy
    var key = $(".key"), rows = sites.map(function (h, i) { return [h, SITE_COLOURS[i % SITE_COLOURS.length]]; });
    if (files) rows.push(["Documents", FILE_COLOUR]);
    if (summaries) rows.push(["Summaries", SUMMARY_COLOUR]);
    key.textContent = "";
    if (rows.length < 2) return;   // one site needs no key
    rows.forEach(function (r) {
      var row = document.createElement("span"), dot = document.createElement("i");
      dot.style.background = "rgb(" + r[1] + ")";
      row.appendChild(dot); row.appendChild(document.createTextNode(r[0]));
      key.appendChild(row);
    });
  }

  function placeholderLinks() {
    sphereSeed();
    G.nodes.forEach(function (a) {
      var near = G.nodes.filter(function (b) { return b !== a; })
        .sort(function (p, q) { return dist2(a, p) - dist2(a, q); }).slice(0, 2);
      near.forEach(function (b) {
        if (G.adj[a.id].indexOf(b.id) < 0) { G.links.push([a, b]); G.adj[a.id].push(b.id); G.adj[b.id].push(a.id); a.deg++; b.deg++; }
      });
    });
  }

  function dist2(a, b) { var x = a.x - b.x, y = a.y - b.y, z = a.z - b.z; return x * x + y * y + z * z; }
  function pathIds(p) {   // every note on an answer's path, once (the summary's notes too)
    var out = [], seen = {};
    function add(id) { if (!seen[id]) { seen[id] = 1; out.push(id); } }
    if (!p) return out;
    ["matched", "linked", "related", "also"].forEach(function (k) { (p[k] || []).forEach(add); });
    if (p.topic && p.topic.notes) p.topic.notes.forEach(add);
    if (p.topic && p.topic.node) add(p.topic.node);   // the summary's own dot
    return out;
  }

  function sphereSeed() {
    var n = G.nodes.length;
    G.nodes.forEach(function (o, i) {   // spread evenly over a sphere (golden spiral), a little depth
      var y = 1 - 2 * (i + 0.5) / n, r = Math.sqrt(1 - y * y), t = i * 2.39996, d = 0.55 + 0.45 * Math.random();
      o.x = Math.cos(t) * r * d; o.y = y * d; o.z = Math.sin(t) * r * d;
    });
  }

  function layout() {   // small 3D force layout, then fit inside the unit sphere
    var N = G.nodes, n = N.length;
    if (N.length && N[0].x === undefined) sphereSeed();
    if (G.links.length && N[0].id >= 0) {
      var k = 0.9 / Math.cbrt(n), iters = Math.max(20, Math.min(160, Math.floor(4e6 / (n * n + 1))));
      for (var it = 0; it < iters; it++) {
        var step = 0.08 * (1 - it / iters) + 0.004;
        N.forEach(function (o) { o.dx = -o.x * 0.05; o.dy = -o.y * 0.05; o.dz = -o.z * 0.05; });
        for (var i = 0; i < n; i++) for (var j = i + 1; j < n; j++) {
          var a = N[i], b = N[j], x = a.x - b.x, y = a.y - b.y, z = a.z - b.z, d = x * x + y * y + z * z + 1e-4;
          var f = k * k / d;
          a.dx += x * f; a.dy += y * f; a.dz += z * f; b.dx -= x * f; b.dy -= y * f; b.dz -= z * f;
        }
        G.links.forEach(function (l) {
          var a = l[0], b = l[1], x = a.x - b.x, y = a.y - b.y, z = a.z - b.z, d = Math.sqrt(x * x + y * y + z * z) + 1e-4;
          var f = d / k * 0.5;
          a.dx -= x * f; a.dy -= y * f; a.dz -= z * f; b.dx += x * f; b.dy += y * f; b.dz += z * f;
        });
        N.forEach(function (o) {
          var m = Math.sqrt(o.dx * o.dx + o.dy * o.dy + o.dz * o.dz) + 1e-9, s = Math.min(m, step) / m;
          o.x += o.dx * s; o.y += o.dy * s; o.z += o.dz * s;
        });
      }
    }
    var cx = 0, cy = 0, cz = 0;
    N.forEach(function (o) { cx += o.x; cy += o.y; cz += o.z; });
    cx /= n || 1; cy /= n || 1; cz /= n || 1;
    var radii = N.map(function (o) { o.x -= cx; o.y -= cy; o.z -= cz; return Math.sqrt(o.x * o.x + o.y * o.y + o.z * o.z); })
      .sort(function (a, b) { return a - b; });
    var r = radii[Math.floor(radii.length * 0.92)] || 1;
    N.forEach(function (o) {
      o.x /= r; o.y /= r; o.z /= r;
      var m = Math.sqrt(o.x * o.x + o.y * o.y + o.z * o.z);
      if (m > 1.05) { o.x *= 1.05 / m; o.y *= 1.05 / m; o.z *= 1.05 / m; }
      o.tw = Math.random() * 6.28;
    });
  }

  /* A view draws the galaxy on one canvas: the small one inside the orb, or the full page. */
  function View(canvas, big) {
    var v = this, ctx = canvas.getContext("2d");
    v.rotY = Math.random() * 6; v.rotX = 0.35; v.spin = calm ? 0.0006 : 0.0025;
    v.dist = big ? 3.4 : 2.3; v.tDist = v.dist;
    v.f = { x: 0, y: 0, z: 0 }; v.tf = { x: 0, y: 0, z: 0 };
    v.lit = {}; v.src = []; v.focus = null; v.hover = null; v.held = 0; v.sparks = [];
    v.pts = [];

    // ---- deep space (full page only)
    var space = big ? makeSpace(Math.min(window.innerWidth, window.innerHeight) < 600) : null;
    var SUN = { x: -0.62, y: -0.48, z: -0.62 };   // where the light comes from, far away
    function cam(x, y, z) {   // a point in the world -> camera space (z is depth ahead)
      var c = v.rc; x -= v.f.x; y -= v.f.y; z -= v.f.z;
      var x1 = x * c[0] - z * c[1], z1 = x * c[1] + z * c[0];
      return { x: x1, y: y * c[2] - z1 * c[3], z: y * c[3] + z1 * c[2] + v.dist };
    }
    function turn(x, y, z) {   // a direction -> camera space (no move, no depth offset)
      var c = v.rc, x1 = x * c[0] - z * c[1], z1 = x * c[1] + z * c[0];
      return { x: x1, y: y * c[2] - z1 * c[3], z: y * c[3] + z1 * c[2] };
    }
    function scr(p) { var s = v.F / p.z; return { x: v.ox + p.x * s, y: v.oy + p.y * s, s: s, z: p.z }; }

    function drawPlanet(p, q, t, dim) {
      var r = p.rad * q.s;
      if (r < 1.2) { ctx.fillStyle = "rgba(220,220,230," + 0.5 * dim + ")"; ctx.fillRect(q.x, q.y, 1.2, 1.2); return; }
      var L = turn(SUN.x, SUN.y, SUN.z), ll = Math.sqrt(L.x * L.x + L.y * L.y) || 1;
      var hx = q.x + L.x / ll * r * 0.75, hy = q.y + L.y / ll * r * 0.75;
      var far = Math.max(0.5, Math.min(1, 1.25 - q.z / 90)) * dim;   // dimmer the farther away
      ctx.save(); ctx.globalAlpha = far;
      if (p.ring) ring(p, q, r, true);
      ctx.save();
      ctx.beginPath(); ctx.arc(q.x, q.y, r, 0, 6.283); ctx.clip();
      ctx.globalAlpha = 1; ctx.fillStyle = "#000"; ctx.fillRect(q.x - r, q.y - r, 2 * r, 2 * r);
      // the surface, sliced in columns and bent round the ball, sliding as it turns
      var T = p.tex, N = Math.max(8, Math.min(48, Math.round(r / 2))), ph = (p.phase + (calm ? 0 : t * p.spin)) % 1;
      for (var i = 0; i < N; i++) {
        var x0 = -1 + 2 * i / N, x1 = -1 + 2 * (i + 1) / N;
        var u0 = (ph + (Math.asin(x0) / Math.PI + 0.5) * 0.5) * T.W, u1 = (ph + (Math.asin(x1) / Math.PI + 0.5) * 0.5) * T.W;
        ctx.drawImage(T.img, u0 % T.W, 0, Math.max(0.5, u1 - u0), T.H, q.x + x0 * r, q.y - r, r * 2 / N + 0.6, r * 2);
      }
      // night side and a soft edge
      var sh = ctx.createRadialGradient(hx, hy, r * 0.05, hx, hy, r * 2.1);
      sh.addColorStop(0, "rgba(0,0,0,0)"); sh.addColorStop(0.3, "rgba(0,0,0,.15)"); sh.addColorStop(0.55, "rgba(1,2,8,.8)"); sh.addColorStop(0.75, "rgba(1,2,8,.97)");
      ctx.fillStyle = sh; ctx.fillRect(q.x - r, q.y - r, 2 * r, 2 * r);
      ctx.fillStyle = "rgba(1,3,10," + (1 - far) + ")"; ctx.fillRect(q.x - r, q.y - r, 2 * r, 2 * r);
      ctx.restore();
      var rim = ctx.createRadialGradient(q.x, q.y, r * 0.9, q.x, q.y, r * 1.12);   // thin atmosphere
      rim.addColorStop(0, "rgba(160,200,255,0)"); rim.addColorStop(0.5, "rgba(160,200,255,.12)"); rim.addColorStop(1, "rgba(160,200,255,0)");
      ctx.fillStyle = rim; ctx.beginPath(); ctx.arc(q.x, q.y, r * 1.12, 0, 6.283); ctx.fill();
      if (p.ring) ring(p, q, r, false);
      ctx.restore();
    }
    function ring(p, q, r, back) {   // the ring: the far half behind the ball, the near half in front
      ctx.save();
      ctx.translate(q.x, q.y); ctx.rotate(p.tilt);
      ctx.beginPath();
      if (back) ctx.rect(-r * 3, -r * 3, r * 6, r * 3); else ctx.rect(-r * 3, 0, r * 6, r * 3);
      ctx.clip();
      for (var k = 0; k < 9; k++) {
        var rr = r * (1.45 + k * 0.1);
        ctx.strokeStyle = "rgba(225,205,170," + (k === 4 ? 0.05 : 0.16 + 0.1 * Math.sin(k * 1.7)) + ")";
        ctx.lineWidth = Math.max(0.6, r * 0.09);
        ctx.beginPath(); ctx.ellipse(0, 0, rr, rr * 0.26, 0, 0, 6.283); ctx.stroke();
      }
      ctx.restore();
    }
    function drawRock(k, q, t, dim) {
      var s = k.size * q.s;
      dim *= Math.max(0.45, Math.min(1, 1.2 - q.z / 50));
      if (s < 0.8) { ctx.fillStyle = "rgba(" + k.col + "," + 0.6 * dim + ")"; ctx.fillRect(q.x, q.y, 1, 1); return; }
      var a = k.ang + (calm ? 0 : t * k.spin), L = turn(SUN.x, SUN.y, SUN.z);
      var gr = ctx.createLinearGradient(q.x + L.x * s, q.y + L.y * s, q.x - L.x * s, q.y - L.y * s);
      gr.addColorStop(0, "rgba(" + k.col + "," + 0.85 * dim + ")"); gr.addColorStop(1, "rgba(8,8,12," + 0.85 * dim + ")");
      ctx.fillStyle = gr; ctx.beginPath();
      k.pts.forEach(function (pt, j) {
        var x = (pt[0] * Math.cos(a) - pt[1] * Math.sin(a)) * pt[2] * s, y = (pt[0] * Math.sin(a) + pt[1] * Math.cos(a)) * pt[2] * s * 0.8;
        if (j) ctx.lineTo(q.x + x, q.y + y); else ctx.moveTo(q.x + x, q.y + y);
      });
      ctx.closePath(); ctx.fill();
    }

    v.sky = space;
    v.space = [];   // what is on screen this frame and can be tapped: [x, y, radius, body]
    function drawSpace(t, dim) {
      v.space = [];
      // stars
      space.stars.forEach(function (s) {
        var p = cam(s.x, s.y, s.z);
        if (p.z < 1) return;
        var q = scr(p), a = (0.22 + s.m * 0.75) * (0.4 + 0.6 * dim) * (calm ? 1 : 0.85 + 0.15 * Math.sin(t / 1400 + s.tw));
        if (q.x < -4 || q.y < -4 || q.x > v.w + 4 || q.y > v.h + 4) return;
        var z = 0.9 + s.m * 1.6;
        ctx.fillStyle = "rgba(" + s.col + "," + a + ")";
        ctx.fillRect(q.x - z / 2, q.y - z / 2, z, z);
        if (s.m > 0.55) {   // the brightest few get faint spikes, as in a telescope picture
          ctx.fillStyle = "rgba(" + s.col + "," + a * 0.25 + ")";
          ctx.fillRect(q.x - z * 4, q.y - 0.3, z * 8, 0.6); ctx.fillRect(q.x - 0.3, q.y - z * 4, 0.6, z * 8);
        }
      });
      // nebulae
      ctx.globalCompositeOperation = "lighter";
      space.nebulae.forEach(function (n) {
        var p = cam(n.x, n.y, n.z);
        if (p.z < 2) return;
        var q = scr(p), r = n.rad * q.s;
        if (q.x + r < 0 || q.y + r < 0 || q.x - r > v.w || q.y - r > v.h) return;
        ctx.globalAlpha = n.a * dim * Math.min(1, (p.z - 2) / (n.rad * 0.8));   // thin out when you are inside it
        ctx.drawImage(n.img, q.x - r, q.y - r, r * 2, r * 2);
        v.space.push([q.x, q.y, r * 0.35, n]);
      });
      ctx.globalAlpha = 1; ctx.globalCompositeOperation = "source-over";
      // planets and asteroids, far ones first
      var bodies = [];
      space.planets.forEach(function (p) { var c = cam(p.x, p.y, p.z); if (c.z > 0.3) bodies.push([c.z, p, c]); });
      space.rocks.forEach(function (k) { var c = cam(k.x, k.y, k.z); if (c.z > 0.3) bodies.push([c.z, k, c]); });
      bodies.sort(function (a, b) { return b[0] - a[0]; });
      bodies.forEach(function (b) {
        var q = scr(b[2]), o = b[1], rr = (o.rad || o.size * 1.3) * q.s;
        if (q.x + rr * 3 < 0 || q.y + rr * 3 < 0 || q.x - rr * 3 > v.w || q.y - rr * 3 > v.h) return;
        if (o.tex) drawPlanet(o, q, t, dim); else drawRock(o, q, t, dim);
        v.space.push([q.x, q.y, Math.max(rr, 10), o]);
      });
    }
    // tap in space: the nearest thing under the finger, planets and rocks before nebulae
    v.pickSpace = function (mx, my) {
      for (var i = v.space.length - 1; i >= 0; i--) {
        var e = v.space[i], dx = e[0] - mx, dy = e[1] - my;
        if (dx * dx + dy * dy < e[2] * e[2]) return e[3];
      }
      return null;
    };
    v.flyTo = function (o) {   // go to a planet, rock or nebula and look at it from close by
      v.lit = {}; v.src = []; v.focus = null;
      v.tf = { x: o.x, y: o.y, z: o.z }; v.tDist = o.fly;
    };

    v.resize = function () {
      var dpr = Math.min(window.devicePixelRatio || 1, 2), w = canvas.clientWidth, h = canvas.clientHeight;
      canvas.width = Math.max(1, w * dpr); canvas.height = Math.max(1, h * dpr);
      v.w = w; v.h = h; v.dpr = dpr;
    };

    // ids: note ids that answered, best first. fly: move the camera to the first one and light it
    // with the pages it links to (the other answering pages still glow); otherwise light them all
    // with their neighbours and fit the whole cluster in view.
    // path (from the server): the notes Emma read on the way to the answer. Then exactly those
    // light up, the answering ones brightest, and the lines between them are the links she followed.
    v.light = function (ids, fly, path) {
      v.lit = {};
      var src = ids.map(function (id) { return G.byId[id]; }).filter(Boolean);
      var onPath = pathIds(path).filter(function (id) { return G.byId[id]; });
      v.path = onPath.length ? true : false;
      onPath.forEach(function (id) { v.lit[id] = 1; });
      src.forEach(function (o, k) {
        v.lit[o.id] = 2;
        if (!v.path && (!fly || k === 0)) G.adj[o.id].forEach(function (nb) { if (!v.lit[nb]) v.lit[nb] = 1; });
      });
      v.focus = fly && src[0] ? src[0].id : null;
      v.src = src.map(function (o) { return o.id; });
      if (fly) src = src.slice(0, 1);   // the camera centres on the top source alone
      if (src.length) {
        // zoom to fit the answering pages and the pages they link to, centred on the answering ones
        var c = { x: 0, y: 0, z: 0 };
        src.forEach(function (o) { c.x += o.x; c.y += o.y; c.z += o.z; });
        c.x /= src.length; c.y /= src.length; c.z /= src.length;
        var r = 0;
        src.forEach(function (o) { r = Math.max(r, Math.sqrt(dist2(o, c))); });
        var near = [];
        if (v.path) onPath.forEach(function (id) { if (!v.lit[id] || v.lit[id] < 2) near.push(Math.sqrt(dist2(G.byId[id], c))); });
        else src.forEach(function (o) { G.adj[o.id].forEach(function (nb) { near.push(Math.sqrt(dist2(G.byId[nb], c))); }); });
        near.sort(function (a, b) { return a - b; });
        // closer in than before (Manj: the dots should show up clearly): one source keeps about
        // half its neighbours in tight view, a cluster keeps its sources and most neighbours
        if (near.length) r = Math.max(r, near[Math.floor((near.length - 1) * (fly ? 0.5 : 0.6))]);
        v.tf = c;
        v.tDist = fly ? Math.max(0.75, Math.min(2.2, 0.55 + r * 1.7)) : Math.max(0.95, Math.min(2.5, 0.7 + r * 1.8));
      }
      if (calm) { v.f = { x: v.tf.x, y: v.tf.y, z: v.tf.z }; v.dist = v.tDist; }
    };

    v.reset = function () { v.lit = {}; v.src = []; v.focus = null; v.path = false; v.tf = { x: 0, y: 0, z: 0 }; v.tDist = big ? 3.4 : 2.3; };

    function project() {
      var cy = Math.cos(v.rotY), sy = Math.sin(v.rotY), cx = Math.cos(v.rotX), sx = Math.sin(v.rotX);
      var F = Math.min(v.w, v.h) * (big ? 0.95 : 0.9), ox = v.w / 2, oy = v.h / 2;
      if (big && full && v.w > 700) ox = (v.w - Math.min(390, v.w * 0.42)) / 2;   // keep clear of the side board
      if (big && full && v.w <= 700) oy = v.h * 0.31;   // below the source card, above the board
      v.F = F; v.ox = ox; v.oy = oy; v.rc = [cy, sy, cx, sx];
      v.pts = G.nodes.map(function (o) {
        var x = o.x - v.f.x, y = o.y - v.f.y, z = o.z - v.f.z;
        var x1 = x * cy - z * sy, z1 = x * sy + z * cy;
        var y1 = y * cx - z1 * sx, z2 = y * sx + z1 * cx + v.dist;
        var s = z2 > 0.12 ? F / z2 : 0;
        return { o: o, x: ox + x1 * s, y: oy + y1 * s, z: z2, s: s };
      });
    }

    v.draw = function (t) {
      var dpr = v.dpr, lerp = calm ? 1 : 0.06;
      if (Date.now() > v.held) v.rotY += v.spin * (state === "thinking" ? 2.5 : 1);
      v.f.x += (v.tf.x - v.f.x) * lerp; v.f.y += (v.tf.y - v.f.y) * lerp; v.f.z += (v.tf.z - v.f.z) * lerp;
      v.dist += (v.tDist - v.dist) * lerp;
      project();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, v.w, v.h);
      var anyLit = false; for (var k in v.lit) { anyLit = true; break; }
      if (space) drawSpace(t, anyLit ? 0.45 : 1);   // dimmer while an answer is lit
      var unit = Math.min(v.w, v.h) / (big ? 420 : 76);
      var breathe = state === "listening" ? 0.15 * Math.sin(t / 180) : 0;

      // links, in the colour of their website (a line between two sites stays pale blue)
      var hotLinks = [];
      G.links.forEach(function (l) {
        var a = v.pts[l[0].i], b = v.pts[l[1].i];
        if (!a.s || !b.s) return;
        // hot: a link the answer travelled (on a path: any line between two notes Emma read)
        var hot = v.lit[l[0].id] && v.lit[l[1].id] && (v.path || v.lit[l[0].id] === 2 || v.lit[l[1].id] === 2);
        if (hot) { hotLinks.push(l); return; }   // drawn last, on top
        var depth = Math.max(0.25, Math.min(1, 3.2 / ((a.z + b.z) / 2)));
        var alpha = (anyLit ? 0.06 : (big ? 0.2 : 0.3)) * depth + breathe * 0.3;
        ctx.lineWidth = big ? 1 : 0.7;
        ctx.strokeStyle = "rgba(" + (l[0].col === l[1].col ? l[0].col : "125,211,252") + "," + alpha + ")";
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      });
      // the answering pages' links light up, in the answering page's colour
      var glow = 0.75 + 0.2 * Math.sin(t / 260);
      hotLinks.forEach(function (l) {
        var a = v.pts[l[0].i], b = v.pts[l[1].i], from = v.lit[l[0].id] >= v.lit[l[1].id] ? l[0] : l[1];
        var c = brighter(from.col);
        ctx.lineWidth = (big ? 2.4 : 1.2) * Math.max(1, unit * 0.5);
        ctx.strokeStyle = "rgba(" + c + "," + (0.25 * glow) + ")";
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
        ctx.lineWidth = big ? 1.4 : 0.9;
        ctx.strokeStyle = "rgba(" + c + "," + glow + ")";
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
        // a signal runs out from the answering page now and then
        if (!calm && Math.random() < (big ? 0.035 : 0.015)) v.sparks.push({ l: l, p: 0, rev: from === l[1], col: c });
      });

      // signals travel along the links while thinking
      if (state === "thinking" && G.links.length && Math.random() < (big ? 0.5 : 0.25)) {
        v.sparks.push({ l: G.links[Math.floor(Math.random() * G.links.length)], p: 0, rev: Math.random() < 0.5 });
      }
      v.sparks = v.sparks.filter(function (sp) {
        sp.p += 0.03;
        if (sp.p >= 1) return false;
        var a = v.pts[sp.l[sp.rev ? 1 : 0].i], b = v.pts[sp.l[sp.rev ? 0 : 1].i];
        if (!a.s || !b.s) return true;
        var x = a.x + (b.x - a.x) * sp.p, y = a.y + (b.y - a.y) * sp.p;
        ctx.fillStyle = "rgba(" + (sp.col || "224,242,254") + ",.95)";
        ctx.beginPath(); ctx.arc(x, y, (big ? 1.8 : 1.1) * Math.max(1, unit * 0.6) * (sp.col ? 1.3 : 1), 0, 6.283); ctx.fill();
        return true;
      });

      // dots, far ones first
      var order = v.pts.filter(function (p) { return p.s; }).sort(function (a, b) { return b.z - a.z; });
      order.forEach(function (p) {
        var o = p.o, lit = v.lit[o.id] || 0;
        var r = (big ? 2.2 : 1.25) * unit * Math.sqrt(3 / p.z) * (1 + Math.min(o.deg, 9) * 0.06);
        var depth = Math.max(0.3, Math.min(1, 3 / p.z));
        var tw = 0.08 * Math.sin(t / 700 + o.tw);
        var a = (anyLit && !lit ? 0.18 : 0.5) * depth + tw + breathe;
        var col = o.col || "186,230,253";
        if (lit === 2) {
          var pulse = 1 + 0.25 * Math.sin(t / (state === "speaking" ? 120 : 300));
          var g = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, r * 7 * pulse);
          g.addColorStop(0, "rgba(" + col + ",.6)"); g.addColorStop(1, "rgba(" + col + ",0)");
          ctx.fillStyle = g; ctx.beginPath(); ctx.arc(p.x, p.y, r * 7 * pulse, 0, 6.283); ctx.fill();
          r *= 1.9; a = 0.97;
          col = brighter(col);
        } else if (lit === 1) { r *= 1.3; a = 0.8; }
        if (o.id === v.hover) { r *= 1.4; a = Math.max(a, 0.85); }
        ctx.fillStyle = "rgba(" + col + "," + Math.max(0.05, Math.min(1, a)) + ")";
        ctx.beginPath(); ctx.arc(p.x, p.y, r, 0, 6.283); ctx.fill();
        if (big) {   // a faint halo keeps the dots soft rather than bold
          ctx.fillStyle = "rgba(" + col + "," + Math.max(0, a * 0.18) + ")";
          ctx.beginPath(); ctx.arc(p.x, p.y, r * 2.4, 0, 6.283); ctx.fill();
        }
      });

      if (big && v.src.length > 1) {   // several answering pages: name each one beside its dot
        ctx.font = "12px system-ui,-apple-system,'Segoe UI',Roboto,sans-serif";
        ctx.textBaseline = "middle";
        var boxes = [];
        v.src.slice(0, 6).forEach(function (id) {
          var o = G.byId[id], p = o && v.pts[o.i];
          if (!p || !p.s || !o.label || id === v.hover || id === v.focus) return;   // the tooltip names those
          var text = o.label.length > 34 ? o.label.slice(0, 33) + "\u2026" : o.label;
          var w = ctx.measureText(text).width, box = [p.x + 10, p.y - 9, w + 10, 18];
          if (box[0] + box[2] > v.w) box[0] = p.x - 10 - box[2];   // keep it on screen
          // skip a name that would sit on top of another (the chips on the board list them all)
          if (boxes.some(function (b) { return box[0] < b[0] + b[2] && b[0] < box[0] + box[2] && box[1] < b[1] + b[3] && b[1] < box[1] + box[3]; })) return;
          boxes.push(box);
          ctx.fillStyle = "rgba(2,6,23,.6)";
          ctx.fillRect(box[0], box[1], box[2], box[3]);
          ctx.fillStyle = "rgba(" + brighter(o.col) + ",.95)";
          ctx.fillText(text, box[0] + 5, p.y);
        });
      }

      if (big) {
        var show = v.hover != null ? v.hover : v.focus;
        var sp = show != null && G.byId[show] && v.pts[G.byId[show].i];
        if (sp && sp.s && sp.o.label) {
          tip.textContent = sp.o.label; tip.style.display = "block";
          tip.style.left = sp.x + "px"; tip.style.top = sp.y + "px";
        } else tip.style.display = "none";
      }
    };

    v.pick = function (mx, my) {
      var best = null, bd = 18 * 18;
      v.pts.forEach(function (p) {
        if (!p.s) return;
        var d = (p.x - mx) * (p.x - mx) + (p.y - my) * (p.y - my);
        if (d < bd) { bd = d; best = p.o; }
      });
      return best;
    };
    v.resize();
  }

  var mini = new View($(".mini"), false), big = new View($(".big"), true);
  var running = false;
  function frame(t) {
    if (full) big.draw(t); else mini.draw(t);
    requestAnimationFrame(frame);
  }
  window.addEventListener("resize", function () { mini.resize(); big.resize(); });

  // drag to turn, wheel or pinch to zoom, tap a dot to fly to it (full page only)
  (function () {
    var c = $(".big"), ptrs = {}, last = null, moved = 0, pinch = 0;
    var FAR = 90;   // how far out you can travel into space
    c.addEventListener("pointerdown", function (e) {
      ptrs[e.pointerId] = { x: e.clientX, y: e.clientY }; moved = 0; last = { x: e.clientX, y: e.clientY };
      try { c.setPointerCapture(e.pointerId); } catch (err) {}
    });
    c.addEventListener("pointermove", function (e) {
      var r = c.getBoundingClientRect();
      if (!ptrs[e.pointerId]) {
        var o = big.pick(e.clientX - r.left, e.clientY - r.top);
        big.hover = o ? o.id : null; return;
      }
      ptrs[e.pointerId] = { x: e.clientX, y: e.clientY };
      var ids = Object.keys(ptrs);
      if (ids.length === 2) {
        var a = ptrs[ids[0]], b = ptrs[ids[1]], d = Math.hypot(a.x - b.x, a.y - b.y);
        if (pinch) big.tDist = big.dist = Math.max(0.6, Math.min(FAR, big.dist * pinch / d));
        pinch = d; moved = 99; return;
      }
      var dx = e.clientX - last.x, dy = e.clientY - last.y;
      moved += Math.abs(dx) + Math.abs(dy);
      big.rotY += dx * 0.006; big.rotX = Math.max(-1.3, Math.min(1.3, big.rotX + dy * 0.006));
      big.held = Date.now() + 4000;
      last = { x: e.clientX, y: e.clientY };
    });
    function up(e) {
      var r = c.getBoundingClientRect();
      if (ptrs[e.pointerId] && moved < 6 && Object.keys(ptrs).length === 1) {
        var o = big.pick(e.clientX - r.left, e.clientY - r.top);
        var far = !o && big.pickSpace(e.clientX - r.left, e.clientY - r.top);
        if (o && o.id >= 0) showSource(o.id);
        else if (far) { big.flyTo(far); hideInfo(); }
        else { big.reset(); hideInfo(); }
      }
      delete ptrs[e.pointerId]; pinch = 0;
    }
    c.addEventListener("pointerup", up);
    c.addEventListener("pointercancel", up);
    c.addEventListener("pointerleave", function () { big.hover = null; });
    c.addEventListener("wheel", function (e) {
      e.preventDefault();
      big.tDist = Math.max(0.6, Math.min(FAR, big.tDist * (e.deltaY > 0 ? 1.12 : 0.89)));
    }, { passive: false });
  })();

  /* ------------------------------------------------------------ where an answer came from */
  var CLUSTER_AT = 4;   // an answer drawn from this many notes or more lights the cluster instead of flying
  var info = $(".info");
  function hideInfo() { info.classList.remove("on"); info.textContent = ""; }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text) e.textContent = text;
    return e;
  }
  function chipRow(ids, cls) {   // page names that fly to their dot when tapped
    var box = el("div", "chips" + (cls ? " " + cls : ""));
    ids.forEach(function (id) {
      var o = G.byId[id];
      if (!o || !o.label) return;
      var b = el("button", "chip", o.label.length > 40 ? o.label.slice(0, 39) + "\u2026" : o.label);
      b.type = "button";
      b.addEventListener("click", function () { showSource(id); });
      box.appendChild(b);
    });
    return box;
  }
  function cardTop(kicker, col) {
    info.textContent = "";
    var x = el("button", "ix", "\u00d7"); x.type = "button"; x.setAttribute("aria-label", "Close");
    x.addEventListener("click", hideInfo);
    var k = el("div", "k"), dot = el("i");
    dot.style.background = dot.style.color = "rgb(" + col + ")";
    k.appendChild(dot); k.appendChild(document.createTextNode(kicker));
    info.appendChild(x); info.appendChild(k);
  }
  function showCard(id, used) {   // used: true when an answer came from this note
    var o = G.byId[id];
    if (!o) return hideInfo();
    var summary = o.group === "summary";
    cardTop(used ? "Answer came from" : (o.group === "files" ? "Document" : summary ? "Summary" : "Page"), o.col);
    info.appendChild(el("div", "t", o.label || "An uploaded document"));
    info.appendChild(el("div", "s", o.group === "files" ? "From a document the clinic added"
      : summary ? "An overview the clinic checked, written from the pages below" : o.site));
    if (o.url) {
      var a = el("a", "go", "Open this page \u2197");
      a.href = o.url; a.target = "_blank"; a.rel = "noopener";
      info.appendChild(a);
    }
    var nbs = G.adj[id].filter(function (nb) { return G.byId[nb] && G.byId[nb].label; });
    if (nbs.length) {
      info.appendChild(el("div", "n", "Linked pages (" + nbs.length + ")"));
      info.appendChild(chipRow(nbs.slice(0, 8), "more"));
    }
    info.classList.add("on");
  }
  function showCluster(ids) {
    var o = G.byId[ids[0]];
    cardTop("Answer drew on " + ids.length + " notes", o ? o.col : "186,230,253");
    info.appendChild(el("div", "s d", "The glowing path shows the pages Emma read and the links she followed. Tap one to look closer."));
    info.appendChild(chipRow(ids.slice(0, 10)));
    info.classList.add("on");
  }
  function showSource(id) { big.light([id], true); showCard(id, false); }
  // How Emma found the answer, in one line under the card: the pages that fit the question,
  // the pages she followed links to, and the summary she used.
  function pathLine(path) {
    if (!path) return "";
    var parts = [], m = (path.matched || []).length, l = (path.linked || []).length;
    if (m) parts.push(m + " page" + (m > 1 ? "s" : "") + " fit your question");
    if (l) parts.push("followed links to " + l + " more");
    var r = (path.related || []).length;
    if (r) parts.push(r + " related page" + (r > 1 ? "s" : ""));
    if (path.topic && path.topic.title) parts.push("summary: " + path.topic.title);
    return parts.length ? "How Emma found it: " + parts.join(" \u00b7 ") : "";
  }
  function proveAnswer(ids, path) {
    if (ids.length >= CLUSTER_AT) { big.light(ids, false, path); showCluster(ids); }
    else { big.light(ids, true, path); showCard(ids[0], true); }
    var line = pathLine(path);
    if (line) info.appendChild(el("div", "s d p", line));
  }

  /* ------------------------------------------------------------ conversation */
  /* Voice diagnostics for the site owner: event names only (never what was said),
     sent to the server log so a "it went quiet" report can be traced. */
  var trail = [], trailTimer = null;
  function note(ev) {
    trail.push(ev + "@" + ((Date.now() / 1000) % 1000).toFixed(1));
    if (trail.length > 40) trail.shift();
    if (trailTimer) clearTimeout(trailTimer);
    trailTimer = setTimeout(sendTrail, /error|blocked|stuck/.test(ev) ? 200 : 4000);
  }
  function sendTrail() {
    trailTimer = null;
    if (!trail.length) return;
    var body = JSON.stringify({ events: trail.join(" "), page: location.host, ua: navigator.userAgent.slice(0, 160) });
    trail = [];
    try { fetch(API + "/api/voice-log", { method: "POST", headers: { "Content-Type": "application/json" }, body: body, keepalive: true }).catch(function () {}); } catch (e) {}
  }

  /* Keep the phone screen on while a conversation is going. Without this, Android turns the
     screen off mid-talk, the page is hidden, and the microphone stops. The browser drops the
     lock by itself whenever the page is hidden, so it is asked for again on return. Where the
     browser has no wake lock (or the orb sits in an iframe that is not allowed one), listening
     still picks up again by itself when the visitor unlocks the phone. */
  var WAKE_IDLE_MS = 60000;   // after she goes quiet, let the screen sleep after a minute
  var wakeLock = null, wakeAsking = false, wakeWant = false, wakeTimer = null, lastTalk = 0, resumeOnShow = false;
  function wakeOn() {
    lastTalk = Date.now(); wakeWant = true;
    if (wakeTimer) { clearTimeout(wakeTimer); wakeTimer = null; }
    if (wakeLock || wakeAsking || document.hidden || !navigator.wakeLock) return;
    wakeAsking = true;
    navigator.wakeLock.request("screen").then(function (l) {
      wakeAsking = false;
      if (!wakeWant) { l.release().catch(function () {}); return; }
      wakeLock = l; note("wake-on");
      l.addEventListener("release", function () { if (wakeLock === l) wakeLock = null; });
    }).catch(function (e) { wakeAsking = false; note("wake-refused:" + (e && e.name)); });
  }
  function wakeOff(now) {
    if (wakeTimer) { clearTimeout(wakeTimer); wakeTimer = null; }
    if (!now) { wakeTimer = setTimeout(function () { wakeTimer = null; wakeOff(true); }, WAKE_IDLE_MS); return; }
    wakeWant = false;
    var l = wakeLock; wakeLock = null;
    if (l) { note("wake-off"); l.release().catch(function () {}); }
  }

  function setState(s, msg) {
    if (s !== state) note("state:" + s);
    if (s === "idle") { if (state !== "idle" || wakeWant) wakeOff(!open); } else wakeOn();
    state = s;
    wrap.classList.remove("listening", "thinking", "speaking");
    if (s !== "idle") wrap.classList.add(s);
    statusEl.textContent = msg || "";
  }

  /* The Appointment Phone Card: the clinic's number with Call (opens the phone dialer) and WhatsApp buttons. */
  var ICON_CALL = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2c.3-.3.7-.4 1-.2 1.1.4 2.3.6 3.6.6.6 0 1 .4 1 1V20c0 .6-.4 1-1 1A17 17 0 0 1 3 4c0-.6.4-1 1-1h3.5c.6 0 1 .4 1 1 0 1.3.2 2.5.6 3.6.1.3 0 .7-.2 1z"/></svg>';
  var ICON_WA = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2a10 10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2zm0 18.2c-1.5 0-3-.4-4.3-1.2l-.3-.2-3 .8.8-2.9-.2-.3A8.2 8.2 0 1 1 12 20.2zm4.5-6.1c-.2-.1-1.5-.7-1.7-.8-.2-.1-.4-.1-.6.1l-.8 1c-.1.2-.3.2-.5.1a6.7 6.7 0 0 1-3.3-2.9c-.3-.4.3-.4.7-1.3.1-.2 0-.3 0-.4l-.8-1.8c-.2-.5-.4-.4-.6-.4h-.5c-.2 0-.4.1-.7.3-.2.3-.9.9-.9 2.2s.9 2.5 1 2.7c.1.2 1.8 2.8 4.4 3.9 1.6.7 2.3.8 3.1.6.5-.1 1.5-.6 1.7-1.2.2-.6.2-1.1.1-1.2l-.6-.3z"/></svg>';
  var ICON_WEB = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M19 4h-1V2h-2v2H8V2H6v2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2zm0 16H5V9h14v11zm-8.5-2.6L7 13.9l1.4-1.4 2.1 2.1 5.1-5.1 1.4 1.4z"/></svg>';
  function el(tag, cls, text) { var e = document.createElement(tag); e.className = cls; if (text) e.textContent = text; return e; }
  function cardLink(cls, href, icon, label, newTab) {
    var a = el("a", cls); a.href = href;
    if (newTab) { a.target = "_blank"; a.rel = "noopener"; }
    a.innerHTML = icon; a.appendChild(document.createTextNode(label));
    a.addEventListener("click", function (e) { e.stopPropagation(); note("appt:" + cls.split(" ")[0].slice(5)); });
    return a;
  }
  // The Appointment Phone Card (Call and WhatsApp) and the Book Online Card (the owner's booking sites).
  function apptCard(c) {
    if (!c) return null;
    var out = document.createDocumentFragment(), any = false;
    if (/^tel:\+\d{7,15}$/.test(c.tel || "") && /^https:\/\/wa\.me\/\d{7,15}(\?|$)/.test(c.whatsapp || "")) {
      var box = el("div", "appt"); box.setAttribute("role", "group"); box.setAttribute("aria-label", "Appointment Phone Card");
      box.appendChild(el("div", "appt-t", "Book an appointment"));
      box.appendChild(el("div", "appt-n", c.phone || c.tel.slice(4)));
      box.appendChild(el("div", "appt-s", "Call us, or send a WhatsApp message."));
      var b = el("div", "appt-b");
      b.appendChild(cardLink("appt-call", c.tel, ICON_CALL, "Call", false));
      b.appendChild(cardLink("appt-wa", c.whatsapp, ICON_WA, "WhatsApp", true));
      box.appendChild(b); out.appendChild(box); any = true;
    }
    var links = (c.online || []).filter(function (l) { return l && l.label && /^https:\/\/[^\s<>"']+$/.test(l.url || ""); });
    if (links.length) {
      var on = el("div", "appt appt-online"); on.setAttribute("role", "group"); on.setAttribute("aria-label", "Book Online Card");
      on.appendChild(el("div", "appt-t", "Book online"));
      var ob = el("div", "appt-b appt-col");
      links.slice(0, 4).forEach(function (l) { ob.appendChild(cardLink("appt-web", l.url, ICON_WEB, l.label, true)); });
      on.appendChild(ob); out.appendChild(on); any = true;
    }
    return any ? out : null;
  }

  function add(cls, text, bookUrl, chips, card) {
    var d = document.createElement("div");
    d.className = "m " + cls;
    d.textContent = text;
    if (bookUrl && /^https?:\/\//i.test(bookUrl)) {
      var a = document.createElement("a");
      a.className = "book"; a.href = bookUrl; a.target = "_blank"; a.rel = "noopener";
      a.textContent = "Book an appointment";
      d.appendChild(document.createElement("br")); d.appendChild(a);
    }
    if (chips && chips.length) {
      var box = document.createElement("div"); box.className = "chips";
      chips.forEach(function (id) {
        var b = document.createElement("button"); b.className = "chip"; b.type = "button";
        b.textContent = G.byId[id].label;
        b.addEventListener("click", function () { goFull(); showSource(id); });
        box.appendChild(b);
      });
      d.appendChild(box);
    }
    var appt = apptCard(card);
    if (appt) { d.appendChild(appt); d.classList.add("wide"); }
    log.appendChild(d);
    log.scrollTop = log.scrollHeight;
  }

  /* ------------------------------------------------------------ voice (browser) */
  // Prefer a calm British English female voice; neural "Natural"/"Online" voices sound far less robotic.
  var FEMALE = /female|google us english|libby|sonia|maisie|hazel|susan|serena|kate|stephanie|martha|fiona|moira|tessa|karen|samantha|zira|aria|jenny/i;
  var voice = null;
  function pickVoice() {
    if (!synth) return null;
    var all = synth.getVoices() || [];
    if (!all.length) return null;
    function score(v) {
      var lang = (v.lang || "").toLowerCase().replace("_", "-"), sc = 0;
      if (lang === "en-gb") sc += 100; else if (lang.indexOf("en") === 0) sc += 40; else return -1;
      if (FEMALE.test(v.name)) sc += 30;
      if (/natural|online|neural|premium|enhanced/i.test(v.name)) sc += 20;
      if (/google/i.test(v.name)) sc += 8;
      if (/male\b/i.test(v.name) && !/female/i.test(v.name)) sc -= 40;
      return sc;
    }
    var best = null, bs = -1;
    all.forEach(function (v) { var sc = score(v); if (sc > bs) { bs = sc; best = v; } });
    return best;
  }
  if (synth) {
    voice = pickVoice();
    if (synth.addEventListener) synth.addEventListener("voiceschanged", function () { voice = pickVoice(); });
  }

  // Whole sentences, queued together, so speech flows instead of stopping and starting.
  function sentences(text) {
    var parts = String(text).replace(/\s+/g, " ").match(/[^.!?]+[.!?]+["')\]]*|[^.!?]+$/g) || [text];
    var out = [], cur = "";
    parts.forEach(function (p) {
      p = p.trim(); if (!p) return;
      if ((cur + " " + p).length < 320) cur = cur ? cur + " " + p : p;
      else { if (cur) out.push(cur); cur = p; }
    });
    if (cur) out.push(cur);
    return out;
  }

  /* ------------------------------------------------------------ Kokoro voice (server) */
  // When the server has Emma's Kokoro voice (cfg.voice === "kokoro"), every device hears the
  // same voice. The answer goes in short pieces: each one is fetched while the one before plays,
  // and the first is kept short so she starts sooner (the same rule as the JARVIS voice helper).
  // Any failure carries on with the browser's own voice for the rest of the answer.
  var AC = window.AudioContext || window.webkitAudioContext, actx = null, playing = null;
  // Failed answers in a row; after 3 the rest of the visit uses the browser voice. A success resets it.
  var kokoroFails = 0, speakGen = 0, lastEnd = 0;
  function unlockAudio() {   // inside a click or tap, so the page may play sound afterwards
    if (!AC || MUTED) return;
    try { if (!actx) actx = new AC(); if (actx.state !== "running") actx.resume(); } catch (e) { actx = null; }
  }
  function useKokoro() { return cfg.voice === "kokoro" && !!actx && kokoroFails < 3; }
  // Titles and short forms said in full: "Dr. Manjunath" otherwise reads as the end of a sentence,
  // which split it into its own piece and left a long pause after "Doctor".
  var SAY = [[/\bDrs\.?(?=\s|$)/g, "Doctors"], [/\bDr\.?(?=\s|$)/g, "Doctor"], [/\bProf\.(?=\s|$)/g, "Professor"],
    [/\bMrs\.(?=\s|$)/g, "Mrs"], [/\bMr\.(?=\s|$)/g, "Mister"], [/\bMs\.(?=\s|$)/g, "Ms"],
    [/\be\.g\.,?/gi, "for example,"], [/\bi\.e\.,?/gi, "that is,"], [/\bvs\.(?=\s|$)/gi, "versus"],
    [/\bapprox\.(?=\s|$)/gi, "approximately"], [/\bNo\.(?=\s*\d)/g, "Number"]];
  function sayable(t) { t = String(t); SAY.forEach(function (r) { t = t.replace(r[0], r[1]); }); return t; }
  // Piece sizes grow: a short first piece so she starts at once, then each piece a little longer
  // than the last. The server makes speech faster than she speaks it, so while one piece plays
  // the next (only somewhat longer) is ready in time. One short piece followed by a long one
  // left a pause of 5 to 7 seconds after the first sentence.
  var PIECE_WORDS = [8, 10, 14, 18, 24, 32];
  function words(t) { return t.split(" ").filter(Boolean); }
  var CLAUSE_END = /[,;:\u2014\u2013]["'\u201d\u2019)\]]*$/;
  function cutAt(w, max) {   // where to cut a run of words longer than max: after the last comma (or
    var i;                   // ; : dash) within max words, else the first one up to 6 words past it,
    for (i = Math.min(max, w.length - 3) - 1; i >= 2; i--) if (CLAUSE_END.test(w[i])) return i + 1;
    for (i = max; i < Math.min(max + 6, w.length - 3); i++) if (CLAUSE_END.test(w[i])) return i + 1;
    return Math.min(max, w.length);   // else at max words
  }
  function pieces(text) {
    var parts = String(text).replace(/\s+/g, " ").match(/[^.!?]+[.!?]+["')\]]*|[^.!?]+$/g) || [text];
    var out = [], cur = [];
    function budget() { return PIECE_WORDS[Math.min(out.length, PIECE_WORDS.length - 1)]; }
    parts.forEach(function (p) {
      p = p.trim(); if (!/[\p{L}\p{N}]/u.test(p)) return;   // nothing to say (a dash, an emoji)
      var w = words(p);
      // a very short opener ("Of course!") is not a piece on its own: it would play in a second
      // while the next one is still being made, leaving a pause
      if (cur.length >= 5 && cur.length + w.length > budget()) { out.push(cur.join(" ")); cur = []; }
      while (cur.length + w.length > budget() + 4 && w.length > 4) {   // one long sentence: cut it up
        var n = cutAt(w, budget() - cur.length);
        if (n <= 0) break;
        out.push(cur.concat(w.slice(0, n)).join(" ")); cur = []; w = w.slice(n);
      }
      cur = cur.concat(w);
    });
    if (cur.length) out.push(cur.join(" "));
    return out;
  }

  // While the answer is being written (usually 3 to 5 seconds), two short sentences so she is not
  // left in silence. A few of them, never the same one twice running; made once per visit (and
  // kept by the server for every visitor), so they play at once. data-filler="off" turns them off.
  var FILLERS = [
    "Let me look into that for you. I'm just gathering the details now.",
    "That's a good question. Give me a moment while I find the right information for you.",
    "Let me just check that for you. I want to make sure I give you an accurate answer.",
    "One moment, please. I'm getting a little more information to help you.",
    "Bear with me for a moment. I'm looking through what we have on that."];
  var FILLER_AFTER_MS = 1200, FILLER_ON = !(script && script.getAttribute("data-filler") === "off");
  var fillerBufs = {}, fillerLast = -1, fillerSrc = null, fillerDone = Promise.resolve(), fillersAsked = false;
  function whenQuiet() {   // until Emma is neither thinking nor speaking, so answers come first
    return new Promise(function (res) {
      (function check() { if (state === "thinking" || state === "speaking") setTimeout(check, 1000); else res(); })();
    });
  }
  function prepareFillers() {   // after she first speaks, one at a time, never ahead of an answer
    if (fillersAsked || !FILLER_ON || !useKokoro()) return;
    fillersAsked = true;
    FILLERS.reduce(function (prev, f) {
      return prev.then(whenQuiet).then(function () { return fetchPiece(f, true); })
        .then(function (b) { if (b) fillerBufs[f] = b; }).catch(function () {});
    }, Promise.resolve());
  }
  function playFiller() {
    if (!FILLER_ON || !useKokoro() || fillerSrc) return;
    var ready = FILLERS.map(function (f, k) { return k; }).filter(function (k) { return fillerBufs[FILLERS[k]] && k !== fillerLast; });
    if (!ready.length) return;
    var k = ready[Math.floor(Math.random() * ready.length)];
    fillerLast = k;
    if (actx.state !== "running") actx.resume();
    var src = actx.createBufferSource();
    src.buffer = fillerBufs[FILLERS[k]]; src.connect(actx.destination);
    fillerSrc = src;
    fillerDone = new Promise(function (res) {
      src.onended = function () { if (fillerSrc === src) fillerSrc = null; res(); };
    });
    note("filler:" + k);
    src.start();
  }
  function stopFiller() {
    var f = fillerSrc; fillerSrc = null;
    if (f) { try { f.onended = null; f.stop(); } catch (e) {} }
    fillerDone = Promise.resolve();
  }
  // Each piece is cut to at most this much silence at its start and end (seconds). Kokoro leaves
  // some quiet at both ends of every piece, and two pieces in a row added up to a long pause.
  var LEAD_GAP = 0.03, TAIL_GAP = 0.18;
  function trimSilence(buf) {
    try {
      var d = buf.getChannelData(0), n = d.length, rate = buf.sampleRate, th = 0.01, a = 0, b = n - 1;
      while (a < n && Math.abs(d[a]) < th) a++;
      while (b > a && Math.abs(d[b]) < th) b--;
      if (a >= b) return buf;
      a = Math.max(0, a - Math.floor(LEAD_GAP * rate)); b = Math.min(n - 1, b + Math.floor(TAIL_GAP * rate));
      if (a === 0 && b === n - 1) return buf;
      var out = actx.createBuffer(buf.numberOfChannels, b - a + 1, rate);
      for (var c = 0; c < buf.numberOfChannels; c++) out.getChannelData(c).set(buf.getChannelData(c).subarray(a, b + 1));
      return out;
    } catch (e) { return buf; }
  }
  // onReady (optional) runs once the server has made this piece and it starts to download, so
  // the next piece can be asked for while this one downloads and decodes.
  function fetchPiece(p, retried, onReady) {
    return fetch(API + "/api/speak", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: p }) })
      .then(function (r) {
        if (onReady) { onReady(); onReady = null; }
        if (r.status === 204) return null;
        if (!r.ok) throw new Error("http-" + r.status);
        return r.arrayBuffer();
      })
      .then(function (b) {
        if (!b) return null;
        return new Promise(function (res, rej) { actx.decodeAudioData(b, res, rej); })   // callback form for older Safari
          .then(trimSilence);
      })
      .catch(function (e) {   // one more try before giving the piece to the browser voice
        if (onReady) { onReady(); onReady = null; }
        if (retried) throw e;
        note("kokoro-retry:" + (e && e.message || "decode"));
        return new Promise(function (r) { setTimeout(r, 400); }).then(function () { return fetchPiece(p, true); });
      });
  }
  function speakKokoro(text, finish, gen, fallback) {
    // Pieces are asked for one after another, starting now: the server makes them in order and
    // keeps working ahead while earlier ones play. (Asking for two at once let the server make a
    // long second piece before a short first one.)
    // The next piece is asked for as soon as the server has finished this one (not after it has
    // also downloaded and decoded here), so the server is never left idle between pieces.
    var list = pieces(text), got = [], prev = Promise.resolve();
    list.forEach(function (p, k) {
      var ready;
      var started = new Promise(function (res) { ready = res; });
      got[k] = prev.then(function () { return gen === speakGen ? fetchPiece(p, false, ready) : (ready(), null); });
      got[k].catch(function () {});
      prev = started;
    });
    var i = 0;
    function step() {
      if (gen !== speakGen) return;
      if (i >= list.length) { note("kokoro-end"); kokoroFails = 0; finish(); return; }
      var idx = i++;
      (idx === 0 ? Promise.all([got[0], fillerDone]).then(function (r) { return r[0]; }) : got[idx]).then(function (buf) {
        if (gen !== speakGen) return;
        if (!buf) { step(); return; }
        if (actx.state !== "running") actx.resume();
        var src = actx.createBufferSource();
        src.buffer = buf; src.connect(actx.destination);
        playing = src;
        src.onended = function () { lastEnd = Date.now(); if (playing === src) playing = null; step(); };
        if (idx === 0) note("kokoro-start");
        else if (idx > 0 && src.buffer && Date.now() - lastEnd > 300) note("kokoro-gap:" + (Date.now() - lastEnd));
        src.start();
      }).catch(function (e) {
        if (gen !== speakGen) return;
        note("kokoro-fail:" + (e && e.message || "decode"));
        kokoroFails++;   // the browser voice finishes this answer; the next one tries Kokoro again
        fallback(list.slice(idx).join(" "));
      });
    }
    step();
  }

  // The ONE function that speaks. ?mute=1 in the page address silences this tab completely.
  var talking = [], speakWatch = null;   // keep utterances referenced: Chrome drops onend for collected ones
  function speak(text, then) {
    if (speakWatch) { clearInterval(speakWatch); speakWatch = null; }
    stopKokoro();
    var gen = ++speakGen;
    var done = false, finish = function () {
      if (done || gen !== speakGen) return;
      done = true; talking = [];
      if (speakWatch) { clearInterval(speakWatch); speakWatch = null; }
      setState("idle"); if (then) then();
      setTimeout(prepareFillers, 0);
    };
    if (MUTED || !text || (!synth && !useKokoro())) { finish(); return; }
    text = sayable(text);
    setState("speaking", "Speaking…");
    if (useKokoro()) speakKokoro(text, finish, gen, function (rest) { speakBrowser(rest, finish, gen); });
    else speakBrowser(text, finish, gen);
    if (BARGE_IN && SR) listen(true);   // hear "stop" / "wait" while speaking
  }
  // Speaking an answer that arrives a sentence at a time (the local model streams it): each
  // sentence is asked from Kokoro as soon as it arrives, in order, and played after the one before.
  // end(rest) adds what is left of the final answer; then speech finishes when the last piece plays.
  function speakStream(then) {
    if (speakWatch) { clearInterval(speakWatch); speakWatch = null; }
    stopKokoro();
    var gen = ++speakGen, done = false, ended = false, started = false, waiting = false, failed = false, looping = false;
    var finish = function () {
      if (done || gen !== speakGen) return;
      done = true; talking = [];
      if (speakWatch) { clearInterval(speakWatch); speakWatch = null; }
      setState("idle"); if (then) then();
      setTimeout(prepareFillers, 0);
    };
    var browser = MUTED || (!synth && !useKokoro()) ? "mute" : (useKokoro() ? "" : "browser");
    var queued = "", list = [], got = [], prev = Promise.resolve(), i = 0;
    function add(text) {
      pieces(text).forEach(function (p) {
        var k = list.length, ready;
        list.push(p);
        var asked = new Promise(function (res) { ready = res; });
        got[k] = prev.then(function () { return gen === speakGen ? fetchPiece(p, false, ready) : (ready(), null); });
        got[k].catch(function () {});
        prev = asked;
      });
    }
    function toBrowser() {
      if (browser === "mute" || !queued.trim()) { finish(); return; }
      speakBrowser(queued, finish, gen);
    }
    function step() {
      if (gen !== speakGen || failed) return;
      if (i >= list.length) {
        if (ended) { note("kokoro-end"); kokoroFails = 0; finish(); } else waiting = true;
        return;
      }
      var idx = i++;
      (idx === 0 ? Promise.all([got[0], fillerDone]).then(function (r) { return r[0]; }) : got[idx]).then(function (buf) {
        if (gen !== speakGen) return;
        if (!buf) { step(); return; }
        if (actx.state !== "running") actx.resume();
        var src = actx.createBufferSource();
        src.buffer = buf; src.connect(actx.destination);
        playing = src;
        src.onended = function () { lastEnd = Date.now(); if (playing === src) playing = null; step(); };
        if (idx === 0) note("kokoro-start-stream");
        else if (Date.now() - lastEnd > 300) note("kokoro-gap:" + (Date.now() - lastEnd));
        src.start();
      }).catch(function (e) {
        if (gen !== speakGen) return;
        note("kokoro-fail:" + (e && e.message || "decode"));
        kokoroFails++;
        failed = true;   // the browser voice says the rest once the answer is complete
        queued = list.slice(idx).join(" ") + " " + queued;
        if (ended) toBrowser();
      });
    }
    function push(text) {
      text = text && sayable(text);
      if (!text || gen !== speakGen) return;
      if (!started) {
        started = true;
        setState("speaking", "Speaking…");
        if (BARGE_IN && SR) listen(true);
      }
      if (browser || failed) { queued += " " + text; return; }
      add(text);
      if (!looping) { looping = true; step(); }
      else if (waiting) { waiting = false; step(); }
    }
    return {
      push: push,
      end: function (rest) {
        if (gen !== speakGen) return;
        push(rest);
        ended = true;
        if (!started) { finish(); return; }
        if (browser || failed) { toBrowser(); return; }
        if (waiting) { waiting = false; step(); }
      }
    };
  }
  function speakBrowser(text, finish, gen) {
    if (!synth || !text) { finish(); return; }
    synth.cancel();
    if (!voice) voice = pickVoice();
    var chunks = sentences(text), left = chunks.length, started = Date.now(), quiet = 0;
    // Safety net: some browsers never fire onend. When nothing is speaking for a moment, carry on.
    speakWatch = setInterval(function () {
      if (gen !== speakGen) { clearInterval(speakWatch); speakWatch = null; return; }
      if (synth.speaking || synth.pending) { quiet = 0; return; }
      if (Date.now() - started > 800 && ++quiet >= 3) { note("tts-no-onend"); finish(); }
    }, 250);
    chunks.forEach(function (c) {
      var u = new SpeechSynthesisUtterance(c);
      talking.push(u);
      u.lang = "en-GB";
      try { if (voice) { u.voice = voice; u.lang = voice.lang; } } catch (e) {}
      u.rate = 0.92; u.pitch = 0.95; u.volume = 1;   // calmer, more mature
      u.onstart = function () { note("tts-start"); };
      u.onend = function () { if (--left <= 0) { note("tts-end"); finish(); } };
      u.onerror = function (e) {
        if (e && (e.error === "interrupted" || e.error === "canceled")) {   // cut off on purpose
          if (speakWatch) { clearInterval(speakWatch); speakWatch = null; } return;
        }
        note("tts-error:" + (e && e.error));
        if (--left <= 0) finish();
      };
      synth.speak(u);
    });
  }
  function stopKokoro() {
    var p = playing; playing = null;
    if (p) { try { p.onended = null; p.stop(); } catch (e) {} }
  }
  function shutUp() { speakGen++; stopKokoro(); stopFiller(); if (synth) synth.cancel(); }

  /* Listening. Recognition finalises a phrase at every pause, and people pause mid-sentence,
     so final results are buffered and sent only after FINISH_MS of quiet. "stop" and "wait"
     skip the buffer and act at once. */
  var buffer = "", lastFinal = "", finishTimer = null;
  function clearBuffer() { buffer = ""; lastFinal = ""; if (finishTimer) { clearTimeout(finishTimer); finishTimer = null; } }
  // Android Chrome marks each growing partial as final ("Need to", "Need to know", ...).
  // A final that extends the last one replaces it; a repeat or a shorter copy is dropped.
  function addFinal(t) {
    var a = lastFinal.toLowerCase(), b = t.toLowerCase();
    if (lastFinal && b.indexOf(a) === 0) buffer = buffer.slice(0, buffer.length - lastFinal.length) + t;
    else if (lastFinal && a.indexOf(b) === 0) return;
    else buffer = buffer ? buffer + " " + t : t;
    lastFinal = t;
  }

  function interrupt(word) {
    clearBuffer();
    shutUp();
    convo++;                      // drop any answer still on its way
    try { if (recog) recog.abort(); } catch (e) {}
    if (word === "stop") setState("idle", "Stopped. Tap to speak.");
    else { setState("idle"); listen(); setState("listening", "Waiting… go ahead."); }
  }

  var recogLive = false, quietRestarts = 0, silentRounds = 0, listenSince = 0;
  var REST_MS = 120000;   // keep listening through about two minutes of silence

  // Background noise comes through as stray sounds ("hmm", "a") or guesses the service itself
  // doubts. Drop those; real short answers like "yes" or "no" still count.
  var NOISE = /^(a|ah|uh|um|umm|hm|hmm|mm|mhm|er|erm|oh|the|and|i)$/;
  function isNoise(t, conf) {
    var w = t.toLowerCase().replace(/[^a-z0-9 ]/g, "").trim();
    if (!w || w.length < 2 || NOISE.test(w)) return true;
    return typeof conf === "number" && conf > 0 && conf < 0.35 && w.split(" ").length < 3;
  }

  /* When recognition hears nothing, measure the microphone directly for two seconds. This tells
     a silent microphone apart from a speech service problem, and which device each one uses
     (Chrome's speech recognition uses the computer's default microphone). A loudness number and
     whether the site's microphone is the default one; no audio and no device name is kept or sent. */
  function micCheck() {
    var md = navigator.mediaDevices;
    if (!md || !md.getUserMedia || !(window.AudioContext || window.webkitAudioContext)) return;
    md.getUserMedia({ audio: true }).then(function (stream) {
      var ctx = new (window.AudioContext || window.webkitAudioContext)();
      var an = ctx.createAnalyser(); an.fftSize = 1024;
      ctx.createMediaStreamSource(stream).connect(an);
      var buf = new Float32Array(an.fftSize), peak = 0, n = 0;
      var t = setInterval(function () {
        an.getFloatTimeDomainData(buf);
        var sum = 0; for (var i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
        peak = Math.max(peak, Math.sqrt(sum / buf.length));
        if (++n < 20) return;
        clearInterval(t);
        var label = (stream.getAudioTracks()[0] || {}).label || "?";
        stream.getTracks().forEach(function (tr) { tr.stop(); });
        try { ctx.close(); } catch (e) {}
        md.enumerateDevices().then(function (ds) {
          var def = ds.filter(function (d) { return d.kind === "audioinput" && d.deviceId === "default"; })[0];
          // not the devices' names (they can carry a person's name), only whether the two are the same one
          var bare = function (l) { return String(l || "").replace(/^[^-]{1,20} - /, ""); };   // "Default - Mic" -> "Mic"
          var same = def ? (bare(def.label) === bare(label) ? "yes" : "no") : "?";
          note("mic-check level=" + peak.toFixed(3) + " site-mic-is-default=" + same);
          if (peak > 0.02) setState(state, "Your microphone works, but Chrome's speech service isn't getting it. Make this mic the default in your computer's sound settings, then reload.");
          else setState(state, "Your microphone is sending silence. Check it isn't muted, and pick the right one in your computer's sound settings.");
        }).catch(function () {});
      }, 100);
    }).catch(function (e) { note("mic-check-error:" + (e && e.name)); });
  }
  function listen(interruptOnly, isRestart) {
    if (!SR || !open) return;
    if (document.hidden) {   // the screen went off or the tab is behind: listen again on return
      if (!interruptOnly) { resumeOnShow = true; setState("idle", "Tap to speak, or type below."); }
      return;
    }
    if (!isRestart) { quietRestarts = 0; listenSince = Date.now(); }
    var my = convo;
    clearBuffer();
    var old = recog;
    if (old && recogLive) {
      // Chrome refuses to start a new recogniser while the old one is still closing: wait for it.
      recog = null;
      var go = function () { if (go) { go = null; if (my === convo && open) listen(interruptOnly, isRestart); } };
      old.onend = function () { recogLive = false; if (go) go(); };
      try { old.abort(); } catch (e) {}
      setTimeout(function () { recogLive = false; if (go) go(); }, 400);
      if (!interruptOnly) setState("listening", "Listening…");
      return;
    }
    var r = recog = new SR();
    r.lang = (voice && voice.lang) || "en-GB";
    r.continuous = true;
    r.interimResults = true;
    r.maxAlternatives = 1;
    r.onresult = function (e) {
      if (r !== recog) return;
      for (var i = e.resultIndex; i < e.results.length; i++) {
        var t = e.results[i][0].transcript.trim(), word = t.toLowerCase().replace(/[^a-z ]/g, "").trim();
        if (STOP_WORDS.test(word)) { interrupt(/^(stop|cancel|quiet|enough)/.test(word) ? "stop" : "wait"); return; }
        if (interruptOnly) continue;   // while speaking, only stop/wait count (never our own voice)
        if (t) silentRounds = 0;
        if (e.results[i].isFinal && t) {
          if (isNoise(t, e.results[i][0].confidence)) { note("sr-dropped"); continue; }
          note("sr-final"); addFinal(t);
        }
      }
      if (interruptOnly) return;
      if (buffer || e.results[e.results.length - 1][0].transcript.trim()) {   // more speech: restart the wait
        if (finishTimer) clearTimeout(finishTimer);
        finishTimer = setTimeout(function () {
          finishTimer = null;
          if (r !== recog || my !== convo) return;
          var text = buffer.trim(); buffer = "";
          if (!text) return;
          try { r.stop(); } catch (err) {}
          askQuestion(text);
        }, FINISH_MS);
      }
    };
    r.onstart = function () { note("sr-start" + (interruptOnly ? "-bargein" : "")); if (r === recog) recogLive = true; };
    r.onerror = function (e) {
      note("sr-error:" + e.error);
      if (e.error === "no-speech" && !interruptOnly && ++silentRounds >= 2) {
        setState("listening", "I can't hear anything. Check the microphone Chrome is using (the mic icon in the address bar), or type below.");
        if (silentRounds === 2) micCheck();
      }
      if (e.error === "audio-capture" && !interruptOnly) setState("idle", "No microphone found. You can type your question instead.");
      if (e.error === "network" && !interruptOnly) setState("idle", "Voice needs an internet connection. You can type instead.");
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        wrap.classList.add("typing");
        if (!interruptOnly) setState("idle", "Microphone is blocked. You can type your question instead.");
      }
    };
    r.onend = function () {
      note("sr-end");
      if (r === recog) recogLive = false;
      if (r !== recog || interruptOnly) return;
      if (!buffer && !finishTimer && my === convo && state === "listening") {
        // the browser stops after some silence: keep listening for about two minutes, then rest
        if (open && Date.now() - listenSince < REST_MS && quietRestarts++ < 30) listen(false, true);
        else setState("idle", "Tap to speak, or type below.");
      }
    };
    if (!interruptOnly && !(isRestart && silentRounds >= 2)) setState("listening", "Listening…");
    var tries = 0;
    (function start() {
      try { r.start(); }
      catch (e) {   // "already started" while the last one closes: try again shortly
        note("sr-start-refused");
        if (++tries < 5 && r === recog) setTimeout(start, 250);
        else if (!interruptOnly) setState("idle", "Tap to speak, or type below.");
      }
    })();
  }

  function askQuestion(text) {
    convo++;                      // a new question: drop older answers and any leftover speech
    clearBuffer();
    try { if (recog) recog.abort(); } catch (e) {}
    goFull();
    add("q", text);
    setState("thinking", "Thinking…");
    var my = convo;
    // a filler line if the answer takes a moment (not for "hello" or "thanks")
    var fillerTimer = words(text).length >= 4 ? setTimeout(function () {
      if (my === convo && state === "thinking") playFiller();
    }, FILLER_AFTER_MS) : null;
    var talk = null;   // the sentences spoken so far, while the local model is still writing
    function shown(res) {
      clearTimeout(fillerTimer);
      if (my !== convo) return;
      var j = res.j;
      var answer = res.ok ? j.answer : (j.error || j.detail || "Sorry, something went wrong.");
      // the galaxy shows where the answer came from: small talk moves nothing; up to 3 notes:
      // fly to the top one, light it and its neighbours, open its card; 4 or more: light the cluster
      var src = (res.ok && j.intent === "answer" && j.sources || []).filter(function (id) { return G.byId[id]; });
      if (src.length) proveAnswer(src, j.path);
      else if (res.ok && (j.intent === "not_covered" || j.intent === "appointment")) { big.reset(); hideInfo(); }
      var named = src.filter(function (id) { return G.byId[id].label; });
      add("a", answer, j.intent === "not_covered" ? j.appointment_url : "", named.length > 1 ? named : null,
          res.ok && j.intent === "appointment" ? j.appointment_card : null);
      if (res.ok) history.push({ q: text, a: answer });
      var after = function () { if (open && SR && !wrap.classList.contains("typing")) listen(); };
      if (talk) talk.end(res.ok ? res.rest : answer);
      else speak(answer, after);
    }
    function line(l) {
      if (!l.trim() || my !== convo) return;
      var m;
      try { m = JSON.parse(l); } catch (e) { return; }
      if (m.say) {
        clearTimeout(fillerTimer);
        if (!talk) talk = speakStream(function () { if (open && SR && !wrap.classList.contains("typing")) listen(); });
        talk.push(m.say);
      } else if (m.done) {
        var d = m.done;
        shown(d.error ? { ok: false, j: d } : { ok: true, j: d, rest: m.rest });
      }
    }
    fetch(API + "/api/ask-stream", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: text, history: history.slice(-4) })
    }).then(function (r) {
      if (!r.ok) return r.json().catch(function () { return {}; }).then(function (j) { shown({ ok: false, j: j }); });
      if (!r.body || !r.body.getReader || typeof TextDecoder === "undefined") {   // an old browser: all at once
        return r.text().then(function (t) { t.split("\n").forEach(line); });
      }
      var reader = r.body.getReader(), dec = new TextDecoder(), buf = "";
      return (function pump() {
        return reader.read().then(function (c) {
          if (c.done) { if (buf) line(buf); return; }
          buf += dec.decode(c.value, { stream: true });
          var parts = buf.split("\n"); buf = parts.pop();
          parts.forEach(line);
          return pump();
        });
      })();
    }).catch(function () {
        clearTimeout(fillerTimer);
        note("ask-error-blocked");
        if (my !== convo) return;
        var msg = "Sorry, I can't connect right now. Please try again later.";
        if (talk) { talk.end(""); return; }
        add("a", msg); speak(msg);
      });
  }

  var attached = false, afterAttach = [];
  function whenAttached(f) { if (attached) f(); else afterAttach.push(f); }
  // Her name and greeting come from the server. In the page a tap can land before they do: the full-page view opens
  // at once, and her message box (and her spoken greeting) wait for them, so she never opens as "Assistant".
  var cfgSettled = false, afterConfig = [];
  function whenConfig(f) { if (cfgSettled) f(); else afterConfig.push(f); }
  function configSettled() { if (cfgSettled) return; cfgSettled = true; while (afterConfig.length) afterConfig.shift()(); }

  // In the page the host leaves the page's flow for the full-page view: hold its place so the page does not move.
  var held = false;
  function holdPlace() {
    if (!INPAGE || !mountEl || held) return;
    held = true;
    mountMinH = mountEl.style.minHeight;
    mountEl.style.minHeight = mountEl.offsetHeight + "px";
  }

  var savedOverflow = "";
  function goFull() {
    if (full) return;
    full = true;
    holdPlace();
    host.style.cssText = HOST_FULL;
    wrap.classList.add("full");
    savedOverflow = document.documentElement.style.overflow;
    document.documentElement.style.overflow = "hidden";
    big.resize();
    big.rotY = mini.rotY; big.rotX = mini.rotX; big.dist = 1.2;   // grow out of the sphere
  }

  function leaveFull() {
    if (!full) return;
    full = false;
    host.style.cssText = HOST_SMALL;
    if (held) { held = false; mountEl.style.minHeight = mountMinH; }
    wrap.classList.remove("full");
    document.documentElement.style.overflow = savedOverflow;
    tip.style.display = "none";
    hideInfo();
    mini.rotY = big.rotY;
    big.reset();
  }

  // Browsers only let a page play sound after a real click, tap or key press (not a hover),
  // so on page load the panel opens quietly with the greeting written, and Emma says it
  // on the first tap of the orb or the panel.
  var AUTO_OPEN = !(script && script.getAttribute("data-autoopen") === "off");
  var greeted = false, waiting = false;
  var TAP_HINT = "Tap here or the orb to talk with {name}.";
  function store(k, v) { try { if (v === undefined) return sessionStorage.getItem(k); sessionStorage.setItem(k, v); } catch (e) { return null; } }

  function openQuiet() {
    if (INPAGE) return;   // in the page nothing opens by itself: the visitor taps the orb
    if (open || !AUTO_OPEN || store("wa-closed") === "1") return;
    open = true; waiting = true;
    note("open-quiet");
    wrap.classList.add("open", "waiting");
    $(".title").textContent = cfg.name || "Assistant";
    if (!log.childNodes.length) add("a", cfg.greeting);
    log.scrollTop = 0;   // start of the greeting, not its end, on a short phone panel
    statusEl.textContent = TAP_HINT.replace("{name}", cfg.name || "me");
  }

  function activate() {   // the first tap after a quiet open: speak the greeting, then listen
    if (!waiting) return;
    waiting = false;
    wrap.classList.remove("waiting", "hover");
    unlockAudio();
    open = false;
    openPanel();
  }

  function openPanel() {
    open = true; convo++; waiting = false;
    wrap.classList.remove("waiting", "hover");
    note("open sr=" + !!SR + " tts=" + !!synth + " voice=" + (useKokoro() ? "kokoro" : (voice ? voice.name : "none")) + " cfg=" + (cfgLoaded ? "ok" : "missing"));
    wrap.classList.add("open");
    $(".title").textContent = cfg.name || "Assistant";
    if (!log.childNodes.length) add("a", cfg.greeting);
    if (!greeted) {
      greeted = true;
      speak(cfg.greeting, function () { if (SR) listen(); });
    } else if (SR) { listen(); }
  }

  function closePanel() {
    open = false; convo++; waiting = false;
    store("wa-closed", "1");   // a visitor who closed it is not shown it again on the next page
    wrap.classList.remove("open", "waiting", "hover");
    leaveFull();
    try { if (recog) recog.abort(); } catch (e) {}
    clearBuffer();
    shutUp();
    resumeOnShow = false;
    setState("idle");
    wakeOff(true);
  }

  // free the microphone when the tab is hidden, so the tab in front can hear; when the visitor
  // comes back (unlocks the phone, returns to the tab) mid-conversation, listen again by itself
  document.addEventListener("visibilitychange", function () {
    if (!open || waiting || !SR) return;
    if (document.hidden) {
      note("tab-hidden");
      if (state === "listening" || state === "thinking" || (state === "idle" && Date.now() - lastTalk < WAKE_IDLE_MS)) resumeOnShow = true;
      if (state !== "listening") return;   // an answer on its way or being spoken carries on
      convo++; clearBuffer();
      try { if (recog) recog.abort(); } catch (e) {}
      setState("idle", "Tap to speak, or type below.");
      return;
    }
    note("tab-shown");
    if (wakeWant) wakeOn();
    if (!resumeOnShow || wrap.classList.contains("typing")) return;
    resumeOnShow = false;
    if (actx && actx.state !== "running") { try { actx.resume().catch(function () {}); } catch (e) {} }
    setTimeout(function () { if (open && !document.hidden && state === "idle") listen(); }, 400);
  });

  $(".orb").addEventListener("click", function () {
    unlockAudio();
    if (INPAGE) {   // in the page: a tap opens the full-page view at once, and she greets and listens
      holdPlace();   // while the orb and its label are still as the page shows them
      goFull();
      if (!open) whenConfig(function () { if (full && !open) openPanel(); });   // not if they closed it meanwhile
      return;
    }
    if (waiting) activate(); else if (open) closePanel(); else openPanel();
  });
  // A tap anywhere on the message box works like the orb: it wakes Emma the first time,
  // and later starts her listening again (or stops her talking and listens).
  $(".panel").addEventListener("click", function (e) {
    var on = function (sel) { return e.target.closest && e.target.closest(sel); };
    if (on(".x")) return;
    if (waiting) {
      if (on(".mic, form")) {   // they chose to speak or type: no greeting
        waiting = false; greeted = true; wrap.classList.remove("waiting", "hover"); statusEl.textContent = "";
        return;
      }
      activate();
      return;
    }
    if (!open || on(".mic, form, a, button, .chip") || state === "thinking" || state === "listening") return;
    unlockAudio(); shutUp(); listen();
  });
  $(".orb").addEventListener("mouseenter", function () { if (waiting) wrap.classList.add("hover"); });
  $(".orb").addEventListener("mouseleave", function () { wrap.classList.remove("hover"); });
  // Owner's choice: while the panel is waiting, the first press of X wakes Emma (that press is
  // the tap the browser needs before she can speak); after that X closes as usual.
  $(".x").addEventListener("click", function () { if (waiting) activate(); else closePanel(); });
  $(".shut").addEventListener("click", closePanel);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && open) closePanel(); });
  micBtn.addEventListener("click", function () { unlockAudio(); shutUp(); listen(); });
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    unlockAudio();
    var t = input.value.trim();
    if (t) { input.value = ""; askQuestion(t); }
  });

  fetch(API + "/api/config").then(function (r) { return r.json(); })
    .then(function (c) { cfgLoaded = true; for (var k in c) if (c[k]) cfg[k] = c[k]; configSettled(); whenAttached(openQuiet); })
    .catch(function () { note("config-error-blocked"); configSettled(); });
  setTimeout(configSettled, 2500);   // a server that never answers must not keep her message box shut
  setGraph(null);
  fetch(API + "/api/graph").then(function (r) { return r.json(); })
    .then(function (g) { if (g && g.nodes && g.nodes.length) setGraph(g); }).catch(function () {});

  // with data-mount, wait for the whole page: the script tag may sit above the element it names
  (document.body && !(MOUNT && document.readyState === "loading") ? Promise.resolve() : new Promise(function (r) { document.addEventListener("DOMContentLoaded", r); }))
    .then(function () {
      var target = null;
      if (MOUNT) { try { target = document.querySelector(MOUNT); } catch (e) {} }
      if (target) {   // sit in the page: goFull()/leaveFull() switch between HOST_FULL and this
        INPAGE = true; mountEl = target;
        HOST_SMALL = HOST_IN_PAGE;
        host.style.cssText = HOST_SMALL;
        wrap.classList.add("center", "inpage");
        $(".l1").textContent = "Ask me anything \u2193";
        target.appendChild(host);
      } else {
        if (MOUNT) note("mount-not-found");
        document.body.appendChild(host);
      }
      attached = true; while (afterAttach.length) afterAttach.shift()();
      mini.resize(); big.resize();
      if (!running) { running = true; requestAnimationFrame(frame); }
    });
})();
