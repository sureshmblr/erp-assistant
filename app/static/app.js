// ERP Assistant front end (no build step).
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var state = { me: null, conversationId: null, lastQuestion: "", busy: false };

  // ---------------------------------------------------------------- helpers
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function show(id, on) { $(id).classList.toggle("hidden", !on); }
  function toast(msg) {
    var t = $("toast"); t.textContent = msg; show("toast", true);
    clearTimeout(toast._t); toast._t = setTimeout(function () { show("toast", false); }, 3500);
  }

  async function api(path, opts) {
    opts = opts || {};
    var headers = opts.headers || {};
    if (state.me && state.me.csrf_token) headers["X-CSRF-Token"] = state.me.csrf_token;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.json);
    }
    var res = await fetch(path, { method: opts.method || "GET", headers: headers, body: opts.body,
                                  credentials: "same-origin" });
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty body */ }
    if (res.status === 401 && path !== "/api/login") { logoutLocal("Your session has ended. Please sign in again."); }
    if (!res.ok) {
      var err = new Error((data && data.detail && (typeof data.detail === "string" ? data.detail : "Request failed")) || "Request failed");
      err.status = res.status; throw err;
    }
    return data;
  }

  // ---------------------------------------------------------------- auth
  async function boot() {
    try { state.me = await api("/api/me"); enterApp(); }
    catch (e) { show("login-view", true); $("login-user").focus(); }
  }

  $("login-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    show("login-error", false);
    $("login-btn").disabled = true; $("login-btn").textContent = "Signing in...";
    try {
      state.me = await api("/api/login", { method: "POST",
        json: { username: $("login-user").value.trim(), password: $("login-pass").value } });
      $("login-pass").value = "";
      enterApp();
    } catch (e) {
      $("login-error").textContent = e.message; show("login-error", true);
    } finally {
      $("login-btn").disabled = false; $("login-btn").textContent = "Sign in";
    }
  });

  $("logout-btn").addEventListener("click", async function () {
    try { await api("/api/logout", { method: "POST" }); } catch (e) { /* ignore */ }
    logoutLocal();
  });

  function logoutLocal(msg) {
    state.me = null; state.conversationId = null;
    show("app-view", false); show("login-view", true);
    if (msg) { $("login-error").textContent = msg; show("login-error", true); }
  }

  function enterApp() {
    var me = state.me;
    show("login-view", false); show("app-view", true);
    document.querySelectorAll(".erp-name").forEach(function (n) { n.textContent = me.erp; });
    $("user-name").textContent = me.full_name;
    $("welcome-name").textContent = (me.full_name || "").split(" ")[0];
    var badges = $("user-profiles"); badges.innerHTML = "";
    me.profiles.forEach(function (p) { badges.appendChild(el("span", "badge", p)); });
    renderStarters(); renderReports(); loadSaved(); loadUploads();
    show("refdata-section", me.is_admin);
    if (me.is_admin) loadRefdata();
    $("input").focus();
  }

  // ---------------------------------------------------------------- sidebar
  function closeMenu() { $("sidebar").classList.remove("open"); show("scrim", false); }
  $("menu-btn").addEventListener("click", function () { $("sidebar").classList.add("open"); show("scrim", true); });
  $("scrim").addEventListener("click", closeMenu);

  function renderStarters() {
    var box = $("starters"); box.innerHTML = "";
    state.me.starters.forEach(function (s) {
      var b = el("button", "chip", s); b.type = "button";
      b.addEventListener("click", function () { ask(s); });
      box.appendChild(b);
    });
  }

  function renderReports() {
    var box = $("reports-list"); box.innerHTML = "";
    if (!state.me.reports.length) { box.appendChild(el("p", "muted small", "No fixed reports for your role yet.")); return; }
    state.me.reports.forEach(function (r) {
      var item = el("div", "report");
      var head = el("button", "link-btn", r.title); head.type = "button";
      var form = el("form", "report-form hidden");
      form.appendChild(el("p", "muted small", r.description));
      r.params.forEach(function (p) {
        var lab = el("label", "small", p.label);
        var inp;
        if (p.type === "select" && p.options) {
          inp = el("select");
          p.options.forEach(function (o) { var opt = el("option", null, o); opt.value = o; inp.appendChild(opt); });
        } else {
          inp = el("input");
          inp.type = p.type === "date" ? "date" : "text";
        }
        inp.name = p.name;
        if (p.default) inp.value = p.default;
        if (p.help) lab.title = p.help;
        lab.appendChild(inp); form.appendChild(lab);
      });
      var run = el("button", "primary small-btn", "Run report"); run.type = "submit";
      form.appendChild(run);
      head.addEventListener("click", function () { form.classList.toggle("hidden"); });
      form.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        var params = {};
        Array.prototype.forEach.call(form.querySelectorAll("input, select"), function (i) { if (i.value) params[i.name] = i.value; });
        run.disabled = true; run.textContent = "Running...";
        closeMenu();
        var pending = addMessage("assistant", "", { pending: "Running " + r.title + "..." });
        try {
          var res = await api("/api/reports/" + encodeURIComponent(r.id) + "/run", { method: "POST", json: { params: params } });
          var md = "**" + r.title + "**\n\n" + res.summary;
          if (res.warnings && res.warnings.length) md += "\n\n" + res.warnings.map(function (w) { return "- " + w; }).join("\n");
          fillMessage(pending, md, [res.file]);
        } catch (e) { fillMessage(pending, "Report failed: " + e.message, [], true); }
        finally { run.disabled = false; run.textContent = "Run report"; }
      });
      item.appendChild(head); item.appendChild(form); box.appendChild(item);
    });
  }

  async function loadSaved() {
    var box = $("saved-list"); box.innerHTML = "";
    var items = await api("/api/saved").catch(function () { return []; });
    if (!items.length) box.appendChild(el("p", "muted small", "Save a question from any answer to re-run it in one click."));
    items.forEach(function (q) {
      var row = el("div", "row");
      var b = el("button", "link-btn", q.title); b.type = "button"; b.title = q.question;
      b.addEventListener("click", function () { closeMenu(); newChat(); ask(q.question); });
      var del = el("button", "icon-btn small", "×"); del.type = "button"; del.setAttribute("aria-label", "Delete");
      del.addEventListener("click", async function () { await api("/api/saved/" + q.id, { method: "DELETE" }); loadSaved(); });
      row.appendChild(b); row.appendChild(del); box.appendChild(row);
    });
  }

  async function loadUploads() {
    var box = $("uploads-list"); box.innerHTML = "";
    var items = await api("/api/uploads").catch(function () { return []; });
    items.forEach(function (u) {
      var row = el("div", "row");
      var b = el("button", "link-btn", u.filename); b.type = "button";
      b.title = "Ask about this file";
      b.addEventListener("click", function () {
        closeMenu(); $("input").value = "Using my uploaded file \"" + u.filename + "\" (upload id " + u.id + "), "; $("input").focus();
      });
      var del = el("button", "icon-btn small", "×"); del.type = "button"; del.setAttribute("aria-label", "Delete");
      del.addEventListener("click", async function () { await api("/api/uploads/" + u.id, { method: "DELETE" }); loadUploads(); });
      row.appendChild(b); row.appendChild(del); box.appendChild(row);
    });
  }

  $("upload-input").addEventListener("change", async function () {
    var f = this.files[0]; if (!f) return;
    var fd = new FormData(); fd.append("file", f);
    try { await api("/api/uploads", { method: "POST", body: fd }); toast("Uploaded " + f.name); loadUploads(); }
    catch (e) { toast(e.message); }
    this.value = "";
  });

  async function loadRefdata() {
    var box = $("refdata-list"); box.innerHTML = "";
    var items = await api("/api/refdata").catch(function () { return []; });
    items.forEach(function (r) {
      var wrap = el("div", "refdata");
      wrap.appendChild(el("div", "small", r.description));
      wrap.appendChild(el("div", "muted small", r.filename ? ("Current: " + r.filename + " (" + new Date(r.created * 1000).toLocaleDateString() + ")") : "Not uploaded yet"));
      var lab = el("label", "upload-btn small", r.filename ? "Replace" : "Upload");
      var inp = el("input"); inp.type = "file"; inp.accept = ".xlsx,.xlsm"; inp.hidden = true;
      inp.addEventListener("change", async function () {
        var f = inp.files[0]; if (!f) return;
        var fd = new FormData(); fd.append("file", f);
        try { await api("/api/refdata/" + r.kind, { method: "POST", body: fd }); toast("Reference data updated"); loadRefdata(); }
        catch (e) { toast(e.message); }
      });
      lab.appendChild(inp); wrap.appendChild(lab); box.appendChild(wrap);
    });
  }

  // ---------------------------------------------------------------- chat
  function newChat() {
    state.conversationId = null;
    var box = $("messages");
    Array.prototype.slice.call(box.children).forEach(function (c) { if (c.id !== "welcome") box.removeChild(c); });
    show("welcome", true);
  }
  $("new-chat-btn").addEventListener("click", function () { closeMenu(); newChat(); $("input").focus(); });

  function addMessage(role, text, opts) {
    opts = opts || {};
    show("welcome", false);
    var m = el("div", "msg " + role);
    var bubble = el("div", "bubble");
    if (opts.pending) { bubble.appendChild(el("span", "typing", opts.pending)); m.classList.add("pending"); }
    else if (role === "user") bubble.textContent = text;
    else bubble.innerHTML = window.renderMarkdown(text);
    m.appendChild(bubble);
    $("messages").appendChild(m);
    m.scrollIntoView({ behavior: "smooth", block: "end" });
    return m;
  }

  function fillMessage(m, md, attachments, isError, question, model) {
    m.classList.remove("pending");
    var bubble = m.querySelector(".bubble");
    bubble.innerHTML = window.renderMarkdown(md || "_(no answer)_");
    if (isError) m.classList.add("error");
    if (attachments && attachments.length) {
      var files = el("div", "attachments");
      attachments.forEach(function (a) {
        var link = el("a", "file", "⬇ " + (a.label || a.filename));
        link.href = "/api/files/" + encodeURIComponent(a.id); link.setAttribute("download", a.filename);
        files.appendChild(link);
      });
      m.appendChild(files);
    }
    if (question && !isError) {
      var actions = el("div", "actions");
      var save = el("button", "ghost small-btn", "☆ Save question"); save.type = "button";
      save.addEventListener("click", async function () {
        var title = window.prompt("Name for this saved question:", question.slice(0, 60));
        if (!title) return;
        try { await api("/api/saved", { method: "POST", json: { title: title, question: question } }); toast("Saved"); loadSaved(); save.disabled = true; }
        catch (e) { toast(e.message); }
      });
      actions.appendChild(save);
      if (model && model.name) {
        var tag = el("span", "model-tag", model.name + " · " + model.tier);
        tag.title = "Answered by " + model.id;
        actions.appendChild(tag);
      }
      m.appendChild(actions);
    }
    m.scrollIntoView({ behavior: "smooth", block: "end" });
  }

  async function ask(text) {
    text = (text || "").trim();
    if (!text || state.busy) return;
    state.busy = true; $("send-btn").disabled = true;
    addMessage("user", text);
    var pending = addMessage("assistant", "", { pending: "Looking this up in " + state.me.erp + "..." });
    try {
      var res = await api("/api/chat", { method: "POST", json: { message: text, conversation_id: state.conversationId } });
      state.conversationId = res.conversation_id;
      fillMessage(pending, res.reply, res.attachments, false, text, res.model);
    } catch (e) {
      fillMessage(pending, e.message, [], true);
      if (e.status === 409) state.conversationId = null;
    } finally {
      state.busy = false; $("send-btn").disabled = false; $("input").focus();
    }
  }

  $("composer").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var t = $("input").value; $("input").value = ""; autosize(); ask(t);
  });
  $("input").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); $("composer").requestSubmit(); }
  });
  function autosize() { var t = $("input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 180) + "px"; }
  $("input").addEventListener("input", autosize);

  boot();
})();
