"""The one web page of the self-setup server (selfsetup.py serves it at /).

Plain HTML with a little script and no outside files. It talks only to this same server:
POST /setup/signin (email, password, and the texted code when asked), then shows the connector
address. The password is held in the form until the sign-in finishes and is never saved.
"""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Bottle Rocket: a baby log for Nanit</title>
<style>
  :root { color-scheme: light dark; --ink:#1c2430; --soft:#5b6675; --line:#d9dee5; --bg:#f6f7f9;
          --card:#fff; --go:#2f6fed; --bad:#b3261e; --good:#1b7f4b; }
  @media (prefers-color-scheme: dark) { :root { --ink:#e9edf2; --soft:#9aa5b3; --line:#2c3440;
          --bg:#12161c; --card:#1a2029; --go:#6d9bff; --bad:#ff8a80; --good:#6fd39b; } }
  * { box-sizing: border-box; }
  body { margin:0; font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; color:var(--ink);
         background:var(--bg); }
  main { max-width:34rem; margin:0 auto; padding:1.5rem 1rem 3rem; }
  h1 { font-size:1.5rem; margin:.5rem 0 .25rem; }
  h2 { font-size:1.05rem; margin:1.5rem 0 .4rem; }
  p { margin:.5rem 0; } .soft { color:var(--soft); font-size:.92rem; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:1rem;
          margin-top:1rem; }
  label { display:block; font-weight:600; margin:.8rem 0 .25rem; }
  input[type=email], input[type=password], input[type=text] { width:100%; padding:.65rem .7rem;
          font:inherit; color:inherit; background:transparent; border:1px solid var(--line);
          border-radius:8px; }
  button { font:inherit; font-weight:600; padding:.65rem 1rem; border-radius:8px; border:0;
           background:var(--go); color:#fff; cursor:pointer; margin-top:1rem; }
  button.plain { background:transparent; color:var(--go); border:1px solid var(--line);
                 margin-top:.5rem; }
  button:disabled { opacity:.6; cursor:default; }
  .row { display:flex; gap:1rem; margin-top:.4rem; } .row label { font-weight:400; margin:0; }
  #note { margin-top:.8rem; min-height:1.4rem; } #note.bad { color:var(--bad); }
  #note.good { color:var(--good); }
  .address { font:13px/1.4 ui-monospace,Menlo,monospace; word-break:break-all;
             border:1px dashed var(--line); border-radius:8px; padding:.6rem; margin-top:.4rem; }
  ol { padding-left:1.2rem; margin:.3rem 0; } li { margin:.25rem 0; }
  [hidden] { display:none !important; }
</style>
</head>
<body>
<main>
  <h1>Bottle Rocket</h1>
  <p class="soft">A talk-to-it baby log for Nanit: log bottles, nursing, diapers, pumping,
  naps, solids and medications by talking to Claude or ChatGPT. This is your own private copy.</p>

  <div class="card" id="problem" hidden></div>

  <form class="card" id="signin" hidden>
    <p id="lead">Sign in with your Nanit account to connect this copy to it.</p>
    <div id="step1">
      <label for="email">Nanit email</label>
      <input id="email" type="email" autocomplete="username" required>
      <label for="password">Nanit password</label>
      <input id="password" type="password" autocomplete="current-password" required>
      <label>Show bottle amounts in</label>
      <div class="row">
        <label><input type="radio" name="units" value="oz" checked> ounces</label>
        <label><input type="radio" name="units" value="ml"> millilitres</label>
      </div>
    </div>
    <div id="step2" hidden>
      <label for="code">Code Nanit texted you</label>
      <input id="code" type="text" inputmode="numeric" autocomplete="one-time-code">
    </div>
    <button id="go" type="submit">Sign in</button>
    <div id="note" role="status"></div>
    <p class="soft">Your password is sent to Nanit to sign in and is not saved anywhere. This
    copy keeps only the sign-in Nanit gives back, in your own private storage. Nanit has no
    official way to do this, so it may stop working if Nanit changes something.</p>
  </form>

  <div id="done" hidden>
    <div class="card">
      <h2 style="margin-top:0">You are connected</h2>
      <p>This is your connector address. Anyone who has it can read and change your baby's
      log, so treat it like a password.</p>
      <div class="address" id="connector"></div>
      <button class="plain" type="button" id="copy">Copy address</button>
    </div>
    <div class="card">
      <h2 style="margin-top:0">Bottle amounts</h2>
      <p>The assistant reads amounts back in <strong id="unitsnow"></strong>. You can say
      either unit when you log.</p>
      <button class="plain" type="button" id="switch"></button>
      <span class="soft" id="unitsnote"></span>
    </div>
    <div class="card" id="babies" hidden>
      <h2 style="margin-top:0">Which baby?</h2>
      <div id="babylist"></div>
    </div>
    <div class="card">
      <h2 style="margin-top:0">Add it to Claude</h2>
      <ol>
        <li>Open claude.ai, then Settings, then Connectors.</li>
        <li>Choose "Add custom connector", name it Nanit, and paste the address.</li>
        <li>Start a new chat and say "When was the last feed?"</li>
      </ol>
      <h2>Or ChatGPT</h2>
      <ol>
        <li>Open chatgpt.com, then Settings, then Apps &amp; Connectors.</li>
        <li>Turn on Developer mode, choose Create, paste the address, and pick "No
        authentication".</li>
      </ol>
      <h2>Or Meta Muse</h2>
      <ol>
        <li>Muse has no connector form. In a chat, say: "Connect to my remote MCP server over
        HTTP at this address, no authentication", and paste the address.</li>
        <li>Ask Muse to save the connector so it is there in future chats.</li>
      </ol>
      <p class="soft">Then just say what happened: "35 ml bottle ten minutes ago", "dry diaper",
      "nursed both sides from midnight to 12:11", "napped 40 minutes in the car". A connector added on the web also works in
      the phone app.</p>
    </div>
    <div class="card">
      <h2 style="margin-top:0">Add it to Siri (optional)</h2>
      <p>Say "Hey Siri, Log Baby" and then what happened, or "Hey Siri, Baby Summary" to hear
      how the day is going. Siri handles bottles, nursing and diapers; naps, solids, pumping
      and medications go through your assistant.</p>
      <ol>
        <li>On your iPhone, open this page and tap a shortcut:
        <a id="siri-log" href="https://github.com/cmtemkin/bottle-rocket/raw/main/shortcuts/share/Log%20Baby.shortcut">Log Baby</a> or
        <a id="siri-summary" href="https://github.com/cmtemkin/bottle-rocket/raw/main/shortcuts/share/Baby%20Summary.shortcut">Baby Summary</a>.
        Open the downloaded file and choose Add Shortcut.</li>
        <li>It asks two questions. Paste these two values:</li>
      </ol>
      <label>Address</label>
      <div class="address" id="voiceaddr"></div>
      <button class="plain" type="button" data-copy="voiceaddr">Copy address</button>
      <label>Voice token</label>
      <div class="address" id="voicetoken"></div>
      <button class="plain" type="button" data-copy="voicetoken">Copy token</button>
      <p class="soft">The voice token works like a password too. The shortcuts hold no secrets
      themselves: your answers stay on your phone.</p>
    </div>
    <p class="soft">Keep this page's address. If the assistant ever says the Nanit session has
    expired, come back here and sign in again; your connector address stays the same.</p>
  </div>
</main>
<script>
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var mfaToken = null, voiceToken = null;
  function note(text, kind) { $("note").textContent = text || ""; $("note").className = kind || ""; }
  function send(path, body, token) {
    var headers = { "Content-Type": "application/json" };
    if (token) headers["Authorization"] = "Bearer " + token;
    return fetch(path, { method: "POST", headers: headers, body: JSON.stringify(body) })
      .then(function (r) { return r.json(); });
  }
  var names = { oz: "ounces", ml: "millilitres" };
  function showUnits(units) {
    var other = units === "ml" ? "oz" : "ml";
    $("unitsnow").textContent = names[units];
    $("switch").textContent = "Switch to " + names[other];
    $("switch").onclick = function () {
      send("/setup/options", { units: other }, voiceToken).then(function (r) {
        if (r.ok) { showUnits(r.units); $("unitsnote").textContent = " Saved. It can take a minute to show."; }
        else $("unitsnote").textContent = " " + r.message;
      });
    };
  }
  function show(data) {
    voiceToken = data.voice_token;
    $("connector").textContent = data.connector_url;
    $("voiceaddr").textContent = location.origin;
    $("voicetoken").textContent = data.voice_token;
    showUnits(data.units);
    $("signin").hidden = true; $("done").hidden = false;
    $("password").value = ""; $("code").value = "";
    var babies = data.babies || [];
    if (babies.length > 1 && !data.baby) {
      $("babies").hidden = false;
      babies.forEach(function (baby) {
        var b = document.createElement("button");
        b.type = "button"; b.className = "plain"; b.textContent = baby.name;
        b.style.marginRight = ".5rem";
        b.onclick = function () {
          send("/setup/options", { baby: baby.uid }, voiceToken).then(function (r) {
            $("babylist").textContent = r.ok ? "Using " + baby.name + "." : r.message;
          });
        };
        $("babylist").appendChild(b);
      });
    }
  }
  fetch("/setup/status").then(function (r) { return r.json(); }).then(function (s) {
    if (!s.storage) { $("problem").hidden = false; $("problem").textContent = s.message; return; }
    if (s.set_up) $("lead").textContent =
      "This copy is already connected. Sign in with the same Nanit account to renew it, change ounces or millilitres, or see the connector address again.";
    if (s.units) document.querySelector("input[name=units][value=" + s.units + "]").checked = true;
    $("signin").hidden = false;
  });
  $("signin").addEventListener("submit", function (event) {
    event.preventDefault();
    var units = document.querySelector("input[name=units]:checked").value;
    var body = { email: $("email").value, password: $("password").value, units: units,
                 tz: Intl.DateTimeFormat().resolvedOptions().timeZone };
    if (mfaToken) { body.mfa_token = mfaToken; body.code = $("code").value; }
    $("go").disabled = true; note("Signing in to Nanit...");
    send("/setup/signin", body).then(function (data) {
      $("go").disabled = false;
      if (data.need_code) {
        mfaToken = data.mfa_token; $("step2").hidden = false; $("code").focus();
        $("go").textContent = "Confirm code"; note(data.message, "good"); return;
      }
      if (!data.ok) { note(data.message, "bad"); return; }
      show(data);
    }).catch(function () { $("go").disabled = false; note("Could not reach this server. Try again.", "bad"); });
  });
  Array.prototype.forEach.call(document.querySelectorAll("[data-copy]"), function (button) {
    button.addEventListener("click", function () {
      navigator.clipboard.writeText($(button.getAttribute("data-copy")).textContent).then(function () {
        button.textContent = "Copied";
      });
    });
  });
  $("copy").addEventListener("click", function () {
    navigator.clipboard.writeText($("connector").textContent).then(function () {
      $("copy").textContent = "Copied";
    });
  });
})();
</script>
</body>
</html>
"""
