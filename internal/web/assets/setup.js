/* OpenAccessBridge first-boot setup wizard (§8.1). Talks to /api/admin/setup/*. */
(function () {
  "use strict";
  function post(path, body) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }
  function setStatus(step, ok, msg) {
    var el = document.querySelector('.status[data-step="' + step + '"]');
    if (!el) return;
    el.textContent = (ok ? "✓ " : "✗ ") + (msg || "");
    el.style.color = ok ? "var(--ok)" : "var(--bad)";
  }
  // A refusal says what to do about it, so it stays up until the next attempt
  // instead of being replaced by the periodic refresh.
  var refused = {};
  function showProgress(step, ok, msg) { if (!refused[step]) setStatus(step, ok, msg); }
  function refresh() {
    fetch("/api/admin/setup/state").then(function (r) { return r.json(); }).then(function (s) {
      showProgress("credentials", s.has_credentials && !s.has_default_credential, s.has_credentials ? "set" : "not set");
      showProgress("network", s.network_configured, s.network_configured ? "assigned" : "not assigned");
      showProgress("server", s.server_configured, s.server_configured ? "configured" : "not configured");
      showProgress("profile", s.profile_selected, s.profile_selected ? "selected" : "not selected");
      showProgress("complete", s.complete, s.complete ? "setup complete" : "");
      var exp = document.getElementById("expiry");
      if (s.complete) {
        exp.textContent = "Setup is complete. Setup mode is closed.";
      } else if (s.setup_mode_active) {
        exp.textContent = "Setup mode auto-closes in " + Math.floor(s.expires_in_sec / 60) + "m " + (s.expires_in_sec % 60) + "s.";
      } else {
        exp.textContent = "Setup mode window has elapsed.";
      }
    });
  }
  function handle(promise, step) {
    promise.then(function (r) {
      refused[step] = !r.ok;
      if (r.ok) { setStatus(step, true, "saved"); refresh(); }
      else { r.text().then(function (t) { setStatus(step, false, t); }); }
    }).catch(function () { setStatus(step, false, "error"); });
  }

  document.getElementById("cred-save").addEventListener("click", function () {
    handle(post("/api/admin/setup/credentials", {
      username: document.getElementById("cred-user").value,
      password: document.getElementById("cred-pass").value,
    }), "credentials");
  });
  // --- step 2: the network ports ---
  var PICKERS = { theater: "net-theater", client: "net-client", staff: "net-staff" };
  // Once somebody changes a picker, the 5 s refresh may update the wording of its
  // entries but not its choice.
  var touched = false;

  function portLabel(p, via) {
    var facts = [p.vpn ? "VPN" : p.wireless ? "Wi‑Fi" : "", p.connected ? "connected" : (p.wireless ? "not joined" : "no cable"),
      (p.addresses || []).map(function (a) { return a.split("/")[0]; }).join(", ") || "no address",
      p.name === via ? "you are using this one" : ""];
    return p.name + " — " + facts.filter(Boolean).join(", ");
  }
  function fillPicker(id, ports, chosen, via, none) {
    var sel = document.getElementById(id);
    if (document.activeElement === sel) return; // do not rebuild an open list
    var keep = touched ? sel.value : (chosen || "");
    sel.textContent = "";
    sel.add(new Option(none, ""));
    ports.forEach(function (p) { sel.add(new Option(portLabel(p, via), p.name)); });
    if (keep && !ports.some(function (p) { return p.name === keep; })) {
      sel.add(new Option(keep + " — not present", keep));
    }
    sel.value = keep;
  }
  // Each agreement belongs to one port, so choosing another one asks again.
  var agreed = { "net-share": null, "net-one": null };
  function value(id) { return document.getElementById(id).value; }
  function showSharing(saved) {
    var client = value("net-client"), staff = client !== "" && client === value("net-staff");
    var one = client !== "" && client === value("net-theater");
    Object.keys(agreed).forEach(function (id) {
      if (saved) agreed[id] = saved[id];
      document.getElementById(id).checked = client !== "" && agreed[id] === client;
    });
    document.getElementById("one-box").hidden = !one;
    document.getElementById("one-staff").hidden = !staff;
    document.getElementById("share-box").hidden = one || !staff; // the one-port box covers both
  }
  Object.keys(agreed).forEach(function (id) {
    document.getElementById(id).addEventListener("change", function () {
      touched = true;
      agreed[id] = this.checked ? value("net-client") : null;
    });
  });
  function showStaffPort(d) {
    var st = d.staff_port, el = document.getElementById("staff-state");
    el.className = "";
    el.textContent = "";
    if (!st.interface) {
      el.className = "warn-text";
      el.textContent = "No staff port is set, so these pages open only on the appliance itself.";
      return;
    }
    if (st.problem) {
      el.className = "warn-text";
      el.textContent = st.problem;
    } else if (st.open) {
      el.append("Staff address: ");
      var a = document.createElement("a");
      a.href = st.url;
      a.textContent = st.url;
      el.append(a);
      if (d.via && d.via !== st.interface) {
        el.append(". Move your cable to " + st.interface + " and sign in there. " +
          d.via + " keeps working until you have.");
      }
    }
    if (st.previous && st.previous !== d.via) {
      el.append(" " + st.previous + " also stays open until somebody signs in through " + st.interface + ".");
    }
  }
  function refreshPorts() {
    fetch("/api/admin/setup/ports").then(function (r) {
      if (!r.ok) throw new Error();
      return r.json();
    }).then(function (d) {
      // A box with one port has one possible answer, so it is filled in.
      var sockets = d.ports.filter(function (p) { return !p.vpn; });
      if (!d.theater && !d.client && sockets.length === 1) {
        d.theater = d.client = sockets[0].name;
        d.staff = d.staff || sockets[0].name;
      }
      fillPicker(PICKERS.theater, d.ports, d.theater, d.via, "choose a port");
      fillPicker(PICKERS.client, d.ports, d.client, d.via, "choose a port");
      fillPicker(PICKERS.staff, d.ports, d.staff, d.via, "none — only on the appliance itself");
      showSharing(touched ? null : { "net-share": d.shared ? d.client : null, "net-one": d.one_port ? d.client : null });
      showStaffPort(d);
    }).catch(function () {
      document.getElementById("staff-state").textContent = "The network ports could not be read.";
    });
  }
  Object.keys(PICKERS).forEach(function (k) {
    document.getElementById(PICKERS[k]).addEventListener("change", function () { touched = true; showSharing(null); });
  });
  document.getElementById("net-save").addEventListener("click", function () {
    var saving = post("/api/admin/setup/network", {
      theaterIface: document.getElementById("net-theater").value,
      clientIface: document.getElementById("net-client").value,
      staffIface: document.getElementById("net-staff").value,
      onePort: document.getElementById("net-one").checked,
      staffSharesPatronPort: document.getElementById(
        value("net-client") === value("net-theater") ? "net-one" : "net-share").checked,
    });
    handle(saving, "network");
    saving.then(function (r) { if (r.ok) { touched = false; refreshPorts(); } }, function () {});
  });
  document.getElementById("srv-save").addEventListener("click", function () {
    handle(post("/api/admin/setup/server", {
      auditorium_id: document.getElementById("srv-aud").value,
      cinema_server_ip: document.getElementById("srv-ip").value,
      expected_screen_name: document.getElementById("srv-name").value,
      // §8.5's remaining pins. Sent even when blank so clearing one is possible:
      // a stale pin from a previous room is exactly what this guard is for.
      expected_server_fingerprint: document.getElementById("srv-fp").value,
      physical_port_label: document.getElementById("srv-port").value,
      // §7.2: the room name patrons see. Without it every appliance shows the
      // same build-time default, which is the confusion §8.5 exists to catch.
      auditorium_name: document.getElementById("srv-room").value,
    }), "server");
  });
  document.getElementById("prof-save").addEventListener("click", function () {
    handle(post("/api/admin/setup/profile", { profile: document.getElementById("prof-select").value }), "profile");
  });
  document.getElementById("finish").addEventListener("click", function () {
    post("/api/admin/setup/complete", {}).then(function (r) {
      refused.complete = !r.ok;
      if (r.ok) { setStatus("complete", true, "setup complete"); document.getElementById("result").textContent = "Setup complete. You may now serve patrons."; }
      else { r.text().then(function (t) { setStatus("complete", false, t); }); }
      refresh();
    });
  });

  refresh();
  refreshPorts();
  setInterval(refresh, 5000);
  setInterval(refreshPorts, 5000);
})();
