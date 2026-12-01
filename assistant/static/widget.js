/* Website assistant orb.
   Add to any website, just before </body>:
     <script src="https://YOUR-ASSISTANT-SERVER/widget.js" defer></script>
   Visitors see only a glowing orb. Click it: it says the greeting, listens through the
   visitor's microphone, and speaks the answer through their speakers. If the browser
   has no speech recognition (e.g. Firefox), a small text box is shown instead. */
(function () {
  if (window.__webAssistantOrb) return;
  window.__webAssistantOrb = true;

  var script = document.currentScript || document.querySelector('script[src*="widget.js"]');
  var API = (script && script.getAttribute("data-api")) || (script ? new URL(script.src).origin : "");
  var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  var synth = window.speechSynthesis;
  var cfg = { name: "Assistant", greeting: "How may I help you?", appointment_text: "", appointment_url: "" };
  var history = [], open = false, state = "idle", recog = null, convo = 0;

  var host = document.createElement("div");
  host.style.cssText = "position:fixed;right:24px;bottom:24px;z-index:2147483000;";
  var root = host.attachShadow({ mode: "open" });
  root.innerHTML = '\
<style>\
:host{all:initial}\
*{box-sizing:border-box;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}\
.orb{width:64px;height:64px;border-radius:50%;border:0;cursor:pointer;display:block;margin-left:auto;\
background:radial-gradient(circle at 35% 30%,#e0f2ff 0,#7cc4ff 18%,#3b82f6 45%,#4c1d95 100%);\
box-shadow:0 0 18px 4px rgba(96,165,250,.55),0 6px 20px rgba(0,0,0,.25);animation:float 4s ease-in-out infinite;\
transition:transform .2s}\
.orb:hover{transform:scale(1.07)}\
.orb:focus-visible{outline:3px solid #fff;outline-offset:3px}\
.listening .orb{animation:pulse 1.1s ease-in-out infinite;box-shadow:0 0 28px 10px rgba(52,211,153,.6)}\
.thinking .orb{animation:spin 1.4s linear infinite;filter:hue-rotate(60deg)}\
.speaking .orb{animation:glow .6s ease-in-out infinite alternate}\
@keyframes float{50%{transform:translateY(-5px)}}\
@keyframes pulse{50%{transform:scale(1.12)}}\
@keyframes spin{to{transform:rotate(360deg)}}\
@keyframes glow{to{box-shadow:0 0 34px 14px rgba(167,139,250,.7)}}\
.panel{display:none;width:min(340px,calc(100vw - 48px));margin-bottom:12px;background:#0f172a;color:#e2e8f0;\
border-radius:16px;padding:14px 14px 10px;box-shadow:0 12px 40px rgba(0,0,0,.35);font-size:15px;line-height:1.45}\
.open .panel{display:block}\
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;font-weight:600}\
.x{background:none;border:0;color:#94a3b8;font-size:20px;cursor:pointer;line-height:1}\
.log{max-height:260px;overflow-y:auto;display:flex;flex-direction:column;gap:8px}\
.m{padding:8px 11px;border-radius:12px;max-width:90%;white-space:pre-wrap;word-wrap:break-word}\
.a{background:#1e293b;align-self:flex-start}.q{background:#2563eb;color:#fff;align-self:flex-end}\
.status{font-size:12px;color:#94a3b8;min-height:18px;margin-top:8px}\
.book{display:inline-block;margin-top:6px;background:#22c55e;color:#04210f;font-weight:600;padding:7px 12px;\
border-radius:999px;text-decoration:none}\
form{display:none;gap:6px;margin-top:6px}.typing form{display:flex}\
input{flex:1;border-radius:10px;border:1px solid #334155;background:#1e293b;color:#e2e8f0;padding:8px 10px;font-size:15px}\
.send{border:0;border-radius:10px;background:#2563eb;color:#fff;padding:0 12px;cursor:pointer}\
.mic{border:0;background:#1e293b;color:#e2e8f0;border-radius:10px;padding:6px 10px;cursor:pointer;margin-top:6px}\
</style>\
<div class="wrap">\
  <div class="panel" role="dialog" aria-label="Website assistant">\
    <div class="top"><span class="title"></span><button class="x" aria-label="Close">×</button></div>\
    <div class="log" aria-live="polite"></div>\
    <div class="status"></div>\
    <button class="mic" type="button">🎤 Tap to speak</button>\
    <form><input placeholder="Type your question…" aria-label="Your question"><button class="send">Ask</button></form>\
  </div>\
  <button class="orb" aria-label="Ask our AI assistant"></button>\
</div>';

  var $ = function (s) { return root.querySelector(s); };
  var wrap = $(".wrap"), log = $(".log"), statusEl = $(".status"), micBtn = $(".mic"), form = $("form"), input = $("input");
  if (!SR) wrap.classList.add("typing");
  micBtn.style.display = SR ? "inline-block" : "none";

  function setState(s, msg) {
    state = s;
    wrap.classList.remove("listening", "thinking", "speaking");
    if (s !== "idle") wrap.classList.add(s);
    statusEl.textContent = msg || "";
  }

  function add(cls, text, bookUrl) {
    var d = document.createElement("div");
    d.className = "m " + cls;
    d.textContent = text;
    if (bookUrl && /^https?:\/\//i.test(bookUrl)) {
      var a = document.createElement("a");
      a.className = "book"; a.href = bookUrl; a.target = "_blank"; a.rel = "noopener";
      a.textContent = "Book an appointment";
      d.appendChild(document.createElement("br")); d.appendChild(a);
    }
    log.appendChild(d);
    log.scrollTop = log.scrollHeight;
  }

  function speak(text, then) {
    if (!synth) { if (then) then(); return; }
    synth.cancel();
    var u = new SpeechSynthesisUtterance(text);
    u.lang = document.documentElement.lang || "en-US";
    var done = false, finish = function () { if (!done) { done = true; setState("idle"); if (then) then(); } };
    u.onend = finish; u.onerror = finish;
    setState("speaking", "Speaking…");
    synth.speak(u);
  }

  function listen() {
    if (!SR || !open) return;
    var my = convo;
    try { if (recog) recog.abort(); } catch (e) {}
    recog = new SR();
    recog.lang = document.documentElement.lang || "en-US";
    recog.interimResults = false;
    recog.maxAlternatives = 1;
    var heard = false;
    recog.onresult = function (e) {
      heard = true;
      var text = e.results[0][0].transcript.trim();
      if (text) askQuestion(text);
    };
    recog.onerror = function (e) {
      if (e.error === "not-allowed" || e.error === "service-not-allowed") {
        wrap.classList.add("typing");
        setState("idle", "Microphone is blocked. You can type your question instead.");
      }
    };
    recog.onend = function () { if (!heard && my === convo && state === "listening") setState("idle", "Tap to speak, or type below."); };
    setState("listening", "Listening…");
    try { recog.start(); } catch (e) { setState("idle"); }
  }

  function askQuestion(text) {
    add("q", text);
    setState("thinking", "Thinking…");
    var my = convo;
    fetch(API + "/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: text, history: history.slice(-4) })
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (my !== convo) return;
        var j = res.j;
        var answer = res.ok ? j.answer : (j.error || j.detail || "Sorry, something went wrong.");
        add("a", answer, j.intent === "not_covered" ? j.appointment_url : "");
        if (res.ok) history.push({ q: text, a: answer });
        speak(answer, function () { if (open && SR && !wrap.classList.contains("typing")) listen(); });
      })
      .catch(function () {
        if (my !== convo) return;
        var msg = "Sorry, I can't connect right now. Please try again later.";
        add("a", msg); speak(msg);
      });
  }

  function openPanel() {
    open = true; convo++;
    wrap.classList.add("open");
    $(".title").textContent = cfg.name || "Assistant";
    if (!log.childNodes.length) {
      add("a", cfg.greeting);
      speak(cfg.greeting, function () { if (SR) listen(); });
    } else if (SR) { listen(); }
  }

  function closePanel() {
    open = false; convo++;
    wrap.classList.remove("open");
    try { if (recog) recog.abort(); } catch (e) {}
    if (synth) synth.cancel();
    setState("idle");
  }

  $(".orb").addEventListener("click", function () { open ? closePanel() : openPanel(); });
  $(".x").addEventListener("click", closePanel);
  micBtn.addEventListener("click", function () { if (synth) synth.cancel(); listen(); });
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var t = input.value.trim();
    if (t) { input.value = ""; askQuestion(t); }
  });

  fetch(API + "/api/config").then(function (r) { return r.json(); })
    .then(function (c) { for (var k in c) if (c[k]) cfg[k] = c[k]; }).catch(function () {});

  (document.body ? Promise.resolve() : new Promise(function (r) { document.addEventListener("DOMContentLoaded", r); }))
    .then(function () { document.body.appendChild(host); });
})();
