(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  let signedInUser = null;
  let chartInstances = [];
  let leafletMap = null;
  let cachedDonations = [];
  const page = document.body.dataset.page || "home";
  const t = (key, values) => window.t ? window.t(key, values) : key;
  const translateText = value => window.translateFoodbridgeText ? window.translateFoodbridgeText(value) : String(value);
  const pageLabels = { home: "nav.overview", donor: "nav.donor_dashboard", ngo: "nav.ngo_dashboard", volunteer: "nav.volunteer_dashboard", admin: "nav.admin_dashboard",
    matching: "matching.engine", tracking: "nav.track_donation", analytics: "analytics.impact_visible", safety: "nav.food_safety",
    about: "nav.about", contact: "nav.contact", login: "auth.sign_in", signup: "auth.create_account", profile: "nav.profile" };

  const esc = value => String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[char]));
  const titleCase = value => {
    const source = String(value || "").replaceAll("_", " ").trim();
    const categoryKey = `category.${source.toLowerCase()}`;
    if (t(categoryKey) !== categoryKey) return t(categoryKey);
    const statusKey = `status.${source.toLowerCase().replaceAll(" ", "_")}`;
    if (t(statusKey) !== statusKey) return t(statusKey);
    return translateText(source.replace(/\b\w/g, character => character.toUpperCase()));
  };
  const dateText = value => {
    if (!value) return "Not provided";
    const parsed = new Date(value);
    const locale = { en: "en-IN", kn: "kn-IN", hi: "hi-IN", te: "te-IN" }[window.getFoodbridgeLanguage?.()] || "en-IN";
    return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" });
  };
  const toast = (message, isError = false) => {
    const node = document.createElement("div");
    node.className = `toast${isError ? " error" : ""}`;
    node.textContent = translateText(message);
    $("#toast-region").append(node);
    setTimeout(() => node.remove(), 3800);
  };
  async function api(url, options = {}) {
    const response = await fetch(url, { credentials: "same-origin", ...options });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(translateText(payload.error || `${t("api.request_failed")} (${response.status}).`));
    return payload;
  }
  const formObject = form => Object.fromEntries(new FormData(form).entries());

  function showPage() {
    const active = $(`[data-view="${page}"]`) || $('[data-view="home"]');
    active.classList.add("active");
    $$("[data-nav]").forEach(link => link.classList.toggle("active", link.dataset.nav === page));
    $("#crumb").textContent = t(pageLabels[page] || "nav.overview");
    updateDocumentTitle();
    $("#mobile-menu").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
    document.addEventListener("click", event => {
      if (!event.target.closest("#sidebar") && !event.target.closest("#mobile-menu")) $("#sidebar").classList.remove("open");
    });
    document.addEventListener("error", event => {
      const image = event.target;
      if (image instanceof HTMLImageElement && image.dataset.fallback && image.dataset.fallbackApplied !== "true") {
        image.dataset.fallbackApplied = "true";
        image.src = image.dataset.fallback;
      }
    }, true);
    $("#theme-toggle").addEventListener("click", () => {
      document.body.classList.toggle("light");
      localStorage.setItem("foodbridge-theme", document.body.classList.contains("light") ? "light" : "dark");
    });
    if (localStorage.getItem("foodbridge-theme") === "light") document.body.classList.add("light");
    $("#top-auth").addEventListener("click", () => signedInUser ? signOut() : location.href = "/login");
    $("#auth-quick").addEventListener("click", () => signedInUser ? signOut() : location.href = "/login");
    $("#profile-logout")?.addEventListener("click", signOut);
    $("#notification-button").addEventListener("click", showNotifications);
    $$("[data-toast]").forEach(link => link.addEventListener("click", event => {
      event.preventDefault(); toast(link.dataset.toast);
    }));
    $$(".password-toggle").forEach(button => button.addEventListener("click", () => {
      const input = button.parentElement.querySelector("input");
      input.type = input.type === "password" ? "text" : "password";
      button.textContent = input.type === "password" ? "Show" : "Hide";
    }));
    const orgRole = () => {
      const selected = $('[name="role"]:checked');
      $$("[data-role-fields]").forEach(panel => {
        const active = panel.dataset.roleFields === selected?.value;
        panel.hidden = !active;
        panel.classList.toggle("visible", active);
        $$("input,select,textarea", panel).forEach(control => { control.disabled = !active; });
      });
    };
    $$('[name="role"]').forEach(radio => radio.addEventListener("change", orgRole));
    orgRole();
    if (location.hash === "#request-panel" && $("#request-panel")) $("#request-panel").open = true;
  }

  function updateDocumentTitle() {
    document.title = `${t(pageLabels[page] || "nav.overview")} · Food Donor Matcher AI`;
  }

  async function loadUser() {
    try {
      const result = await api("/api/me");
      signedInUser = result.user;
    } catch (error) {
      toast(error.message, true);
    }
    const profile = $("#profile-mini");
    if (signedInUser) {
      profile.querySelector(".avatar").textContent = signedInUser.name.slice(0, 1).toUpperCase();
      profile.querySelector(".profile-copy").innerHTML =
        `<strong data-no-translate>${esc(signedInUser.name)}</strong><small>${esc(titleCase(signedInUser.role))} ${t("message.account_role")}</small>`;
      $("#auth-quick").textContent = "↪";
      $("#auth-quick").setAttribute("aria-label", t("message.sign_out"));
      $("#top-auth").textContent = t("common.logout");
    }
  }

  async function signOut() {
    try {
      await api("/api/auth/logout", { method: "POST" });
      location.href = "/";
    } catch (error) { toast(error.message, true); }
  }

  function showNotifications() {
    const existing = $(".notification-panel");
    if (existing) { existing.remove(); return; }
    const panel = document.createElement("div");
    panel.className = "notification-panel";
    const accountMessage = signedInUser
      ? `${t("notifications.you_signed_in")} ${titleCase(signedInUser.role)}.`
      : t("notifications.sign_in_updates");
    panel.innerHTML = `<b>${t("notifications.title")}</b><p>${accountMessage}</p><p>${t("notifications.delivery_visible")}</p><button class="button button-outline button-small" onclick="location.href='/tracking'">${t("notifications.open_tracking")}</button>`;
    document.body.append(panel);
    setTimeout(() => panel.remove(), 7000);
  }

  async function loadAnalytics() {
    try {
      const data = await api("/api/analytics");
      $$("[data-stat]").forEach(element => {
        const key = element.dataset.stat;
        const number = Number(data.stats[key] || 0);
        element.textContent = number.toLocaleString();
      });
      $("#mini-meals").textContent = t("stats.meals_estimated_value", { count: Number(data.stats.meals_estimate).toLocaleString() });
      const heroImpact = $("#hero-impact");
      if (heroImpact) heroImpact.textContent = t("stats.partner_org_value", { count: Number(data.stats.ngos).toLocaleString() });
      if (typeof Chart === "undefined" || page !== "analytics") return;
      const palette = ["#a3e635", "#22c55e", "#2dd4bf", "#38bdf8", "#a78bfa", "#fb923c"];
      const base = { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { color: "#9bb0c2", boxWidth: 9, font: { size: 9 } } } } };
      if (!chartInstances.length) {
        chartInstances.push(new Chart($("#category-chart"), {
          type: "doughnut",
          data: { labels: data.categories.map(row => titleCase(row.category)), datasets: [{ data: data.categories.map(row => row.count), backgroundColor: palette, borderColor: "#0c1d32", borderWidth: 3 }] },
          options: { ...base, cutout: "68%" }
        }));
        chartInstances.push(new Chart($("#status-chart"), {
          type: "bar",
          data: { labels: data.statuses.map(row => titleCase(row.status)), datasets: [{ label: t("chart.donations"), data: data.statuses.map(row => row.count), backgroundColor: "#22c55e99", borderRadius: 5 }] },
          options: { ...base, scales: { x: { ticks: { color: "#8da2b5", font: { size: 9 } }, grid: { display: false } }, y: { beginAtZero: true, ticks: { color: "#8da2b5", precision: 0, font: { size: 9 } }, grid: { color: "#ffffff12" } } } }
        }));
      } else {
        chartInstances[0].data.labels = data.categories.map(row => titleCase(row.category));
        chartInstances[0].data.datasets[0].data = data.categories.map(row => row.count);
        chartInstances[1].data.labels = data.statuses.map(row => titleCase(row.status));
        chartInstances[1].data.datasets[0].label = t("chart.donations");
        chartInstances[1].data.datasets[0].data = data.statuses.map(row => row.count);
        chartInstances.forEach(chart => chart.update());
      }
    } catch (error) { toast(error.message, true); }
  }

  async function loadAdminDashboard() {
    const users = $("#admin-users");
    if (!users) return;
    try {
      const data = await api("/api/admin/dashboard");
      $$("[data-admin-stat]").forEach(element => {
        element.textContent = Number(data.stats[element.dataset.adminStat] || 0).toLocaleString();
      });
      users.innerHTML = data.users.length ? data.users.map(item =>
        `<article class="record-item"><div class="record-top"><div class="admin-item-copy"><strong data-no-translate>${esc(item.name)}</strong><small data-no-translate>${esc(item.email)} · ${dateText(item.created_at)}</small></div><span class="status-pill">${esc(titleCase(item.role))}</span></div></article>`
      ).join("") : `<div class="empty-state">No accounts have been registered yet.</div>`;
      $("#admin-donations").innerHTML = data.donations.length ? data.donations.map(item =>
        `<article class="record-item"><div class="record-top"><div class="admin-item-copy"><strong data-no-translate>${esc(item.food_name)}</strong><small>${esc(item.quantity)} ${esc(item.unit)} · <span data-no-translate>${esc(item.pickup_address)}</span></small></div><span class="status-pill status-${esc(item.status)}">${esc(titleCase(item.status))}</span></div></article>`
      ).join("") : `<div class="empty-state">No donations have been posted yet.</div>`;
      $("#admin-feedback").innerHTML = data.feedback.length ? data.feedback.map(item =>
        `<article class="record-item"><div class="admin-item-copy"><strong data-no-translate>${esc(item.name)} · ${esc(item.email)}</strong><small>${dateText(item.created_at)}</small><p data-no-translate>${esc(item.message)}</p></div></article>`
      ).join("") : `<div class="empty-state">No messages have been received yet.</div>`;
    } catch (error) {
      const message = `<div class="empty-state">${esc(translateText(error.message))}</div>`;
      users.innerHTML = message;
      $("#admin-donations").innerHTML = message;
      $("#admin-feedback").innerHTML = message;
    }
  }

  async function loadFeatured() {
    const container = $("#featured-list");
    if (!container) return;
    try {
      const { donations } = await api("/api/featured");
      const photos = {
        produce: "fresh-produce.jpg", dairy: "food-preparation.jpg", prepared: "prepared-meals.jpg",
        bakery: "food-volunteers-4.jpg", canned: "food-volunteers-2.jpg", grains: "vegetable-bowl.jpg"
      };
      container.innerHTML = donations.length ? donations.map(item =>
        `<article class="featured-card"><img class="featured-photo" src="/static/images/${photos[item.category] || "prepared-meals.jpg"}" alt="${esc(t("dynamic.donation_example", { category: titleCase(item.category) }))}" loading="lazy" data-fallback="/static/images/fresh-produce.jpg"><div class="featured-card-top"><span class="food-category">${esc(titleCase(item.category))}</span><span class="featured-spark">✳</span></div><h3 data-no-translate>${esc(item.food_name)}</h3><div class="featured-quantity">${esc(item.quantity)} <small>${esc(item.unit)}</small></div><p>${t("dynamic.best_before")} ${dateText(item.expires_at)}</p><a class="text-link" href="/signup">${t("empty.help_food_home")} <b>↗</b></a></article>`
      ).join("") : `<div class="empty-state featured-empty">No active donations are listed right now. Be the first to share good food.<a class="button button-outline button-small" href="/signup">Join the network ↗</a></div>`;
    } catch (error) {
      container.innerHTML = `<div class="empty-state featured-empty">${esc(translateText(error.message))}</div>`;
    }
  }

  function donationCard(donation, score) {
    const expires = new Date(donation.expires_at);
    const expiryLabel = Number.isNaN(expires.getTime()) ? esc(donation.expires_at) : dateText(donation.expires_at);
    const scoreHtml = score === undefined ? "" : `<div class="score-badge">${Math.round(score)}<small>%</small></div>`;
    return `<article class="donation-card" data-category="${esc(donation.category)}" data-food="${esc(`${donation.food_name} ${donation.donor_name || ""} ${donation.pickup_address}`.toLowerCase())}" data-expiry="${Number.isNaN(expires.getTime()) ? 0 : expires.getTime()}" data-quantity="${Number(donation.quantity)}">
      <div class="donation-top"><div><div class="food-category">${esc(titleCase(donation.category))}</div><h3 data-no-translate>${esc(donation.food_name)}</h3><p><span data-no-translate>${esc(donation.donor_name || t("dynamic.donor_name"))}</span> · <span data-no-translate>${esc(donation.pickup_address)}</span></p></div>${scoreHtml}</div>
      ${donation.image_name ? `<img class="donation-image" src="/static/uploads/${encodeURIComponent(donation.image_name)}" alt="Donation: ${esc(donation.food_name)}" loading="lazy" data-fallback="/static/images/prepared-meals.jpg">` : ""}
      <div class="donation-meta"><span>◫ ${esc(donation.quantity)} ${esc(donation.unit)}</span><span>◷ ${t("dynamic.best_before")} ${expiryLabel}</span><span>♧ ${esc(titleCase(donation.status))}</span></div>
      <div class="donation-actions"><button class="button button-outline button-small" data-track="${donation.id}">${t("dynamic.track")}</button>${signedInUser?.role === "ngo" ? `<a class="button button-primary button-small" href="/matching">${t("dynamic.review_recommendations")} ↗</a>` : ""}</div></article>`;
  }

  async function loadDonations() {
    const target = $("#ngo-list");
    if (!target) return;
    try {
      const radius = $("#nearby-radius")?.value;
      const endpoint = radius ? `/api/donations/nearby?radius_km=${encodeURIComponent(radius)}` : "/api/donations";
      const result = await api(endpoint);
      cachedDonations = result.donations;
      renderNgoList();
      await loadNetworkMap();
    } catch (error) {
      target.innerHTML = `<div class="empty-state">${esc(translateText(error.message))}</div>`;
    }
  }

  async function loadNetworkMap() {
    const container = $("#network-map");
    if (!container || !signedInUser || signedInUser.role !== "ngo" || !window.L) return;
    try {
      const { locations } = await api("/api/locations");
      container.className = "network-leaflet";
      container.innerHTML = "";
      const previousCenter = leafletMap?.getCenter();
      const previousZoom = leafletMap?.getZoom();
      leafletMap?.remove();
      leafletMap = window.L.map(container, { scrollWheelZoom: false }).setView(previousCenter || [20, 0], previousZoom || 2);
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 18,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
      }).addTo(leafletMap);
      const points = locations
        .map(item => [Number(item.latitude), Number(item.longitude)])
        .filter(point => point.every(Number.isFinite));
      locations.filter(item =>
        Number.isFinite(Number(item.latitude)) && Number.isFinite(Number(item.longitude))
      ).forEach(item => {
        const color = item.type === "ngo" ? "#38bdf8" : item.type === "donor" ? "#a78bfa" : "#a3e635";
        const title = item.type === "donation" ? item.name : `${titleCase(item.type)} · ${item.name}`;
        window.L.circleMarker([Number(item.latitude), Number(item.longitude)], {
          radius: 7, color, fillColor: color, fillOpacity: .88, weight: 2
        }).addTo(leafletMap).bindPopup(`<strong data-no-translate>${esc(title)}</strong>${item.category ? `<br>${esc(titleCase(item.category))}` : ""}<br><span data-no-translate>${esc(item.pickup_address)}</span>`);
      });
      if (!previousCenter && points.length === 1) leafletMap.setView(points[0], 12);
      else if (!previousCenter && points.length > 1) leafletMap.fitBounds(points, { padding: [20, 20], maxZoom: 12 });
      setTimeout(() => leafletMap?.invalidateSize(), 100);
    } catch (error) {
      container.className = "map-placeholder";
      container.innerHTML = `<span>⌖</span><strong>${t("empty.map_unavailable")}</strong><small>${esc(translateText(error.message))}</small>`;
    }
  }

  function renderNgoList() {
    const container = $("#ngo-list");
    if (!container) return;
    const term = ($("#donation-search")?.value || "").trim().toLowerCase();
    const category = ($("#category-filter")?.value || "").toLowerCase();
    const sort = $("#sort-filter")?.value || "score";
    let rows = cachedDonations.filter(item => (!term || `${item.food_name} ${item.donor_name} ${item.pickup_address}`.toLowerCase().includes(term))
      && (!category || item.category.toLowerCase() === category));
    rows.sort((a, b) => sort === "fresh" ? new Date(a.expires_at) - new Date(b.expires_at)
      : sort === "quantity" ? Number(b.quantity) - Number(a.quantity) : 0);
    $("#available-count").textContent = `${rows.length} ${t("dynamic.available_count")}`;
    container.innerHTML = rows.length ? rows.map(item => donationCard(item)).join("")
      : `<div class="empty-state">No donations match those filters yet.</div>`;
    bindTrackButtons(container);
  }

  async function loadDonorList() {
    const container = $("#donor-list");
    if (!container) return;
    try {
      const status = $("#donor-status-filter")?.value || "";
      const data = await api(`/api/donations${status ? `?status=${encodeURIComponent(status)}` : ""}`);
      container.innerHTML = data.donations.length ? data.donations.map(item =>
        `<article class="record-item">${item.image_name ? `<img class="donation-image" src="/static/uploads/${encodeURIComponent(item.image_name)}" alt="${t("dynamic.donation_label")} ${item.id}" loading="lazy" data-fallback="/static/images/prepared-meals.jpg">` : ""}<div class="record-top"><div><h3 data-no-translate>${esc(item.food_name)}</h3><p>${esc(item.quantity)} ${esc(item.unit)} · <span data-no-translate>${esc(item.pickup_address)}</span></p></div><span class="status-pill status-${esc(item.status)}">${esc(titleCase(item.status))}</span></div><div class="donation-meta"><span>${t("dynamic.best_before")} ${dateText(item.expires_at)}</span><span>${t("dynamic.donation_id")}${item.id}</span></div><div class="donation-actions"><button class="button button-outline button-small" data-track="${item.id}">${t("dynamic.track_journey")}</button>${item.status === "available" ? `<button class="button button-outline button-small" data-cancel-donation="${item.id}">${t("dynamic.cancel_donation")}</button>` : ""}</div></article>`
      ).join("") : `<div class="empty-state">${t("empty.no_donations")}</div>`;
      bindTrackButtons(container);
      $$("[data-cancel-donation]", container).forEach(button => button.addEventListener("click", async () => {
        if (!await confirmDialog("Cancel this donation?", "This removes the available donation from NGO recommendations.")) return;
        try {
          await api(`/api/donations/${button.dataset.cancelDonation}`, { method: "DELETE" });
          toast(t("message.donation_cancelled"));
          await Promise.all([loadDonorList(), loadMatches(), loadAnalytics()]);
        } catch (error) { toast(error.message, true); }
      }));
    } catch (error) {
      container.innerHTML = `<div class="empty-state">${esc(translateText(error.message))} <a class="text-link" href="/login">${t("message.sign_in")}</a></div>`;
    }
  }

  async function loadFoodRequests() {
    const donorContainer = $("#partner-requests");
    const ngoContainer = $("#ngo-request-list");
    if ((!donorContainer && !ngoContainer) || !signedInUser || !["donor", "ngo"].includes(signedInUser.role)) return;
    try {
      const { requests } = await api("/api/requests");
      const container = signedInUser.role === "donor" ? donorContainer : ngoContainer;
      if (!container) return;
      container.innerHTML = requests.length ? requests.map(request => `<article class="record-item"><div class="record-top"><div><div class="food-category">${esc(titleCase(request.category))} · <span data-no-translate>${esc(request.ngo_name)}</span></div><h3>${esc(request.quantity)} ${esc(request.unit)} ${t("dynamic.requested")}</h3><p data-no-translate>${esc(request.notes || "")}</p></div><span class="status-pill">${esc(titleCase(request.status))}</span></div><div class="donation-meta"><span>${t("dynamic.needed_by")} ${dateText(request.needed_by)}</span></div>${signedInUser.role === "donor" ? `<button class="button button-outline button-small" data-fulfill-request="${request.id}" data-category="${esc(request.category)}" data-quantity="${Number(request.quantity)}" data-unit="${esc(request.unit)}">${t("dynamic.donate_this")} ↗</button>` : ""}</article>`).join("")
        : `<div class="empty-state">${t("empty.no_requests")}</div>`;
      $$("[data-fulfill-request]", container).forEach(button => button.addEventListener("click", () => {
        const form = $("#donation-form");
        form.elements.category.value = button.dataset.category;
        form.elements.quantity.value = button.dataset.quantity;
        form.elements.unit.value = button.dataset.unit;
        form.elements.food_name.focus();
        form.scrollIntoView({ behavior: "smooth", block: "start" });
        toast(t("message.donation_prefilled"));
      }));
    } catch (error) {
      const container = donorContainer || ngoContainer;
      if (container) container.innerHTML = `<div class="empty-state">${esc(translateText(error.message))}</div>`;
    }
  }

  async function loadMatches() {
    const container = $("#match-list");
    if (!container) return;
    if (!signedInUser || !["donor", "ngo"].includes(signedInUser.role)) {
      container.innerHTML = `<div class="empty-state"><strong>${t("empty.match_signin_title")}</strong><p>${t("empty.match_signin_body")}</p><a class="button button-primary button-small" href="/login">${t("message.sign_in")}</a></div>`;
      return;
    }
    try {
      const data = await api("/api/matches");
      container.innerHTML = data.matches.length ? data.matches.map(item => {
        const reasons = String(item.reasons || "").split(" | ").filter(Boolean).map(reason => translateText(reason));
        const contact = signedInUser.role === "ngo"
          ? `<p>${t("dynamic.donor_label")} <span data-no-translate>${esc(item.donor_email)}${item.donor_phone ? ` · ${esc(item.donor_phone)}` : ""}</span></p>`
          : `<p>${t("dynamic.recommended_for")} <span data-no-translate>${esc(item.ngo_name)}${item.ngo_email ? ` · ${esc(item.ngo_email)}` : ""}</span></p>`;
        const summary = signedInUser.role === "donor"
          ? `${t("dynamic.recommended_for")} <span data-no-translate>${esc(item.ngo_name)}</span>`
          : `${t("dynamic.from")} <span data-no-translate>${esc(item.donor_name)} · ${esc(item.pickup_address)}</span>`;
        return `<article class="match-card"><div><div class="food-category">${esc(titleCase(item.category))} · ${esc(item.quantity)} ${esc(item.unit)}</div><h3><span data-no-translate>${esc(item.food_name)}</span> <span class="status-pill status-${esc(item.status)}">${esc(titleCase(item.status))}</span></h3><p>${summary}</p>${contact}<ul class="match-explanation">${reasons.map(reason => `<li>${esc(reason)}</li>`).join("")}</ul><div class="donation-actions">${signedInUser.role === "ngo" && item.status === "recommended" ? `<button class="button button-primary button-small" data-match-action="accept" data-match-id="${item.id}">${t("dynamic.accept_donation")}</button><button class="button button-outline button-small" data-match-action="reject" data-match-id="${item.id}">${t("dynamic.decline")}</button>` : ""}<button class="button button-outline button-small" data-track="${item.donation_id}">${t("dynamic.track_donation")}</button></div></div><div class="match-score-wrap"><div class="score-badge">${Number(item.score).toFixed(0)}<small>%</small></div><small>${t("dynamic.match_score")}</small></div></article>`;
      }).join("") : `<div class="empty-state">${t("empty.no_matches")}</div>`;
      bindTrackButtons(container);
      $$("[data-match-action]", container).forEach(button => button.addEventListener("click", async () => {
        const accepted = button.dataset.matchAction === "accept";
        const confirmed = await confirmDialog(accepted ? t("message.accept_donation") : t("message.decline_recommendation"),
          accepted ? t("message.accept_creates_task") : t("message.marked_declined"));
        if (!confirmed) return;
        try {
          await api(`/api/matches/${button.dataset.matchId}/${button.dataset.matchAction}`, { method: "POST" });
          toast(accepted ? t("message.donation_accepted") : t("message.recommendation_declined"));
          await Promise.all([loadMatches(), loadAnalytics()]);
          if (page === "ngo") await loadDonations();
        } catch (error) { toast(error.message, true); }
      }));
    } catch (error) { container.innerHTML = `<div class="empty-state">${esc(translateText(error.message))}</div>`; }
  }

  async function loadVolunteerTasks() {
    const container = $("#volunteer-list");
    if (!container) return;
    if (!signedInUser || signedInUser.role !== "volunteer") {
      container.innerHTML = `<div class="empty-state"><strong>Volunteer account required.</strong><p>Sign in as a volunteer to claim and update delivery tasks.</p><a class="button button-primary button-small" href="/login">Sign in</a></div>`;
      return;
    }
    try {
      const { deliveries } = await api("/api/deliveries");
      container.innerHTML = deliveries.length ? deliveries.map(item => {
        const canClaim = item.status === "awaiting_volunteer" && !item.volunteer_id;
        const next = { assigned: "picked_up", picked_up: "delivered", delivered: "completed" }[item.status];
        const progress = { awaiting_volunteer: 0, assigned: 15, picked_up: 50, delivered: 80, completed: 100 }[item.status] || 0;
        return `<article class="task-card"><div><div class="task-top"><div><h3 data-no-translate>${esc(item.food_name)}</h3><p>${esc(item.quantity)} ${esc(item.unit)} · ${t("dynamic.pickup_from")} <span data-no-translate>${esc(item.pickup_address)}</span></p></div><span class="status-pill status-${esc(item.status)}">${esc(titleCase(item.status))}</span></div><div class="task-details"><span>♧ ${t("dynamic.donor_label")} <span data-no-translate>${esc(item.donor_name)}</span></span><span>◎ ${t("dynamic.ngo_label")} <span data-no-translate>${esc(item.ngo_name)}</span></span><span>◷ ${t("dynamic.expires_label")} ${dateText(item.expires_at)}</span></div><div class="task-progress"><div class="progress-track"><i style="width:${progress}%"></i></div><small>${progress}% ${t("dynamic.journey")}</small></div></div><div class="score-badge">${item.status === "completed" ? "✓" : "↗"}<small>${t("dynamic.delivery")}</small></div><div class="task-buttons">${canClaim ? `<button class="button button-primary button-small" data-claim="${item.id}">${t("dynamic.accept_task")}</button>` : ""}${next && item.volunteer_id === signedInUser.id ? `<button class="button button-outline button-small" data-next-status="${next}" data-delivery="${item.id}">${titleCase(next)} ${t("dynamic.update")} →</button>` : ""}<button class="button button-outline button-small" data-track="${item.donation_id}">${t("dynamic.track")}</button></div></article>`;
      }).join("") : `<div class="empty-state">${t("empty.no_tasks")}</div>`;
      bindTrackButtons(container);
      $$("[data-claim]", container).forEach(button => button.addEventListener("click", async () => {
        try { await api(`/api/deliveries/${button.dataset.claim}/accept`, { method: "POST" }); toast(t("message.task_accepted")); await loadVolunteerTasks(); }
        catch (error) { toast(error.message, true); }
      }));
      $$("[data-next-status]", container).forEach(button => button.addEventListener("click", async () => {
        const status = button.dataset.nextStatus;
        try {
          await api(`/api/deliveries/${button.dataset.delivery}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status }) });
          toast(`${t("message.delivery_marked")} ${titleCase(status)}.`);
          await Promise.all([loadVolunteerTasks(), loadAnalytics()]);
        } catch (error) { toast(error.message, true); }
      }));
    } catch (error) { container.innerHTML = `<div class="empty-state">${esc(translateText(error.message))}</div>`; }
  }

  async function loadNgoDeliveries() {
    const container = $("#ngo-deliveries-list");
    if (!container) return;
    try {
      const { deliveries } = await api("/api/deliveries");
      container.innerHTML = deliveries.length ? deliveries.map(item =>
        `<article class="record-item"><div class="record-top"><div><h3 data-no-translate>${esc(item.food_name)}</h3><p>${esc(item.quantity)} ${esc(item.unit)} · ${t("dynamic.donation_id")}${item.donation_id}</p></div><span class="status-pill status-${esc(item.status)}">${esc(titleCase(item.status))}</span></div><div class="donation-meta"><span>${t("dynamic.volunteer_label")} <span data-no-translate>${esc(item.volunteer_name || t("dynamic.awaiting_assignment"))}</span></span><span>${t("dynamic.pickup_label")} <span data-no-translate>${esc(item.pickup_address)}</span></span></div><div class="donation-actions"><button class="button button-outline button-small" data-track="${item.donation_id}">${t("dynamic.track_distribution")}</button></div></article>`
      ).join("") : `<div class="empty-state">${t("empty.no_ngo_deliveries")}</div>`;
      bindTrackButtons(container);
    } catch (error) {
      container.innerHTML = `<div class="empty-state">${esc(translateText(error.message))}</div>`;
    }
  }

  function bindTrackButtons(root = document) {
    $$("[data-track]", root).forEach(button => button.addEventListener("click", () => showTracking(button.dataset.track)));
  }
  function confirmDialog(title, body) {
    return new Promise(resolve => {
      $("#modal-root").innerHTML = `<div class="modal-backdrop"><div class="modal" role="dialog" aria-modal="true"><h2>${esc(title)}</h2><p>${esc(body)}</p><div class="modal-actions"><button class="button button-outline" data-answer="no">Go back</button><button class="button button-primary" data-answer="yes">Confirm</button></div></div></div>`;
      $("#modal-root").querySelectorAll("[data-answer]").forEach(button => button.addEventListener("click", () => {
        const answer = button.dataset.answer === "yes"; $("#modal-root").innerHTML = ""; resolve(answer);
      }));
      $("#modal-root").querySelector(".modal-backdrop").addEventListener("click", event => {
        if (event.target.classList.contains("modal-backdrop")) { $("#modal-root").innerHTML = ""; resolve(false); }
      });
    });
  }

  async function showTracking(id) {
    location.href = `/tracking?id=${encodeURIComponent(id)}`;
  }

  async function loadTracking(id) {
    if (!id) return;
    const container = $("#tracking-result");
    if (!container) return;
    try {
      const { tracking: item } = await api(`/api/tracking/${encodeURIComponent(id)}`);
      const steps = ["available", "accepted", "picked_up", "delivered", "completed"];
      const stateName = item.delivery_status === "awaiting_volunteer" ? "accepted" : (item.delivery_status || item.status);
      const stateIndex = item.status === "in_transit" ? 2 : Math.max(steps.indexOf(stateName), 0);
      const labels = ["tracking.listed", "tracking.accepted", "tracking.picked_up", "tracking.delivered", "tracking.complete"];
      container.innerHTML = `<article class="panel tracking-card"><div class="food-category">${t("dynamic.donation_id")}${item.id} · ${esc(titleCase(item.status))}</div><h2 data-no-translate>${esc(item.food_name)}</h2><p class="muted">${esc(item.quantity)} ${esc(item.unit)} · ${t("dynamic.pickup_label")} <span data-no-translate>${esc(item.pickup_address)}</span></p><div class="timeline">${labels.map((key, index) => `<div class="timeline-step ${index <= stateIndex ? "done" : ""}"><i></i><b>${t(key)}</b></div>`).join("")}</div><div class="tracking-people"><span>${t("dynamic.donor_label")} <strong data-no-translate>${esc(item.donor_name)}</strong></span><span>${t("dynamic.ngo_label")} <strong data-no-translate>${esc(item.ngo_name || t("dynamic.awaiting_acceptance"))}</strong></span><span>${t("dynamic.volunteer_label")} <strong data-no-translate>${esc(item.volunteer_name || t("dynamic.awaiting_assignment"))}</strong></span><span>${t("dynamic.pickup_label")} <strong>${esc(dateText(item.pickup_at))}</strong></span><span>${t("dynamic.delivery_label")} <strong>${esc(dateText(item.delivered_at))}</strong></span></div></article>`;
    } catch (error) { container.innerHTML = `<div class="empty-state">${esc(translateText(error.message))}</div>`; }
  }

  function bindForms() {
    $("#login-form")?.addEventListener("submit", async event => {
      event.preventDefault();
      try {
        const result = await api("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(formObject(event.currentTarget)) });
        toast(`${t("message.welcome_back")}, ${result.user.name}.`);
        location.href = `/${result.user.role}`;
      } catch (error) { toast(error.message, true); }
    });
    $("#signup-form")?.addEventListener("submit", async event => {
      event.preventDefault();
      const form = event.currentTarget;
      const data = formObject(form);
      if (data.password.length < 8) { toast(t("message.password_length"), true); return; }
      try {
        const result = await api("/api/auth/register", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
        toast(t("message.account_ready"));
        location.href = `/${result.user.role}`;
      } catch (error) { toast(error.message, true); }
    });
    $("#donation-form")?.addEventListener("submit", async event => {
      event.preventDefault();
      try {
        const result = await api("/api/donations", { method: "POST", body: new FormData(event.currentTarget) });
        const top = result.recommendations?.[0];
        toast(top
          ? `${t("message.donation_published")} ${t("message.best_current_match")} ${top.name} (${top.score}%).`
          : `${t("dynamic.donation_id")}${result.donation_id} ${t("message.donation_published")} ${t("message.no_ngo_registered")}`);
        event.currentTarget.reset();
        await Promise.all([loadDonorList(), loadFoodRequests(), loadAnalytics()]);
      } catch (error) { toast(error.message, true); }
    });
    $("#ngo-request-form")?.addEventListener("submit", async event => {
      event.preventDefault();
      try {
        await api("/api/requests", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(formObject(event.currentTarget)) });
        event.currentTarget.reset();
        toast(t("message.food_request_posted"));
        await loadFoodRequests();
      } catch (error) { toast(error.message, true); }
    });
    $("#donor-status-filter")?.addEventListener("change", loadDonorList);
    ["donation-search", "category-filter", "sort-filter"].forEach(id => $(`#${id}`)?.addEventListener("input", renderNgoList));
    $("#nearby-radius")?.addEventListener("change", loadDonations);
    $("#refresh-donations")?.addEventListener("click", loadDonations);
    $("#refresh-matches")?.addEventListener("click", loadMatches);
    $("#refresh-deliveries")?.addEventListener("click", loadVolunteerTasks);
    $("#tracking-form")?.addEventListener("submit", event => { event.preventDefault(); loadTracking(formObject(event.currentTarget).donation_id); });
    $("#contact-form")?.addEventListener("submit", async event => {
      event.preventDefault();
      try {
        await api("/api/feedback", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(formObject(event.currentTarget)) });
        event.currentTarget.reset(); toast(t("message.feedback_received"));
      } catch (error) { toast(error.message, true); }
    });
    $("#safety-form")?.addEventListener("submit", async event => {
      event.preventDefault();
      const values = formObject(event.currentTarget);
      try {
        const data = await api("/api/safety", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(values)
        });
        const result = $("#safety-result");
        result.innerHTML = `<p>${esc(translateText(data.guidance))}</p><div class="warning-panel"><span>!</span><p>${esc(translateText(data.warning))}</p></div>`;
      } catch (error) { toast(error.message, true); }
    });
  }

  async function boot() {
    showPage();
    await loadUser();
    bindForms();
    loadAnalytics();
    if (page === "home") loadFeatured();
    if (page === "ngo") loadDonations();
    if (page === "ngo") { loadFoodRequests(); loadNgoDeliveries(); }
    if (page === "donor") {
      const status = new URLSearchParams(location.search).get("status");
      if (status) $("#donor-status-filter").value = status;
      loadDonorList();
      loadFoodRequests();
    }
    if (page === "matching") loadMatches();
    if (page === "volunteer") loadVolunteerTasks();
    if (page === "admin") loadAdminDashboard();
    const requestedId = new URLSearchParams(location.search).get("id");
    if (page === "tracking" && requestedId) {
      $("#tracking-form [name='donation_id']").value = requestedId;
      loadTracking(requestedId);
    }
    setInterval(() => {
      if (document.hidden) return;
      if (page === "home" || page === "analytics") loadAnalytics();
      if (page === "admin") loadAdminDashboard();
      if (page === "donor") { loadDonorList(); loadFoodRequests(); }
      if (page === "ngo") { loadDonations(); loadFoodRequests(); loadNgoDeliveries(); }
      if (page === "volunteer") loadVolunteerTasks();
      if (page === "matching") loadMatches();
    }, 15000);
  }
  window.addEventListener("foodbridge:languagechange", () => {
    updateDocumentTitle();
    loadAnalytics();
    if (page === "home") loadFeatured();
    if (page === "ngo") { loadDonations(); loadFoodRequests(); loadNgoDeliveries(); }
    if (page === "donor") { loadDonorList(); loadFoodRequests(); }
    if (page === "matching") loadMatches();
    if (page === "volunteer") loadVolunteerTasks();
    if (page === "admin") loadAdminDashboard();
    if (page === "tracking") {
      const requestedId = new URLSearchParams(location.search).get("id");
      if (requestedId) loadTracking(requestedId);
    }
  });
  boot();
})();
