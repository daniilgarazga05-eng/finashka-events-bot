(() => {
  const tg = window.Telegram?.WebApp;
  tg?.ready();
  tg?.expand();
  tg?.setHeaderColor?.("#17131f");
  tg?.setBackgroundColor?.("#17131f");

  const state = { events: [], pastEvents: [], filter: "all", selected: null, user: tg?.initDataUnsafe?.user || null };
  const $ = (id) => document.getElementById(id);
  const list = $("events");
  const sheet = $("eventSheet");
  let toastTimer;

  if (state.user?.first_name) $("userInitial").textContent = [...state.user.first_name][0].toUpperCase();
  $("profileButton").addEventListener("click", () => {
    if (state.user?.first_name) showToast(`Привет, ${state.user.first_name}!`);
    else showToast("Открой мини-апп из Telegram, чтобы войти в профиль.");
  });

  function esc(value = "") {
    return String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  }

  function formatDate(value, isPast = false) {
    const date = new Date(value.replace(" ", "T") + (value.length === 16 ? ":00" : ""));
    if (Number.isNaN(date.getTime())) return esc(value);
    const dateText = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long" }).format(date);
    if (isPast) return dateText;
    return value.endsWith("00:00") ? `${dateText} · время уточняется` : `${dateText} в ${new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" }).format(date)}`;
  }

  function shortDate(value) {
    const date = new Date(value.replace(" ", "T") + (value.length === 16 ? ":00" : ""));
    if (Number.isNaN(date.getTime())) return "СОБЫТИЕ";
    return new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short" }).format(date).replace(" г.", "").toUpperCase();
  }

  function showToast(message) {
    const toast = $("toast");
    toast.textContent = message;
    toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("show"), 2500);
  }

  async function api(path, options = {}) {
    const headers = { "Content-Type": "application/json", "X-Telegram-Init-Data": tg?.initData || "", ...(options.headers || {}) };
    const response = await fetch(path, { ...options, headers });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || "Не удалось связаться с сервером.");
    return payload;
  }

  function filteredEvents() {
    if (state.filter === "past") return state.pastEvents;
    return state.filter === "mine" ? state.events.filter((event) => event.is_registered) : state.events;
  }

  function draw() {
    const events = filteredEvents();
    $("mineCount").textContent = state.events.filter((event) => event.is_registered).length;
    $("pastCount").textContent = state.pastEvents.length;
    $("eventCount").textContent = state.filter === "past" ? `${state.pastEvents.length} ${plural(state.pastEvents.length, "событие", "события", "событий")} в архиве` : state.events.length ? `${state.events.length} ${plural(state.events.length, "событие", "события", "событий")} впереди` : "Афиша обновляется";
    $("feedTitle").textContent = state.filter === "past" ? "Прошедшие" : state.filter === "mine" ? "Мои планы" : "Ближайшее";
    $("emptyState").hidden = events.length !== 0;
    if (!events.length) {
      list.innerHTML = "";
      $("emptyState").querySelector("h3").textContent = state.filter === "past" ? "Архив только начинается" : state.filter === "mine" ? "Пока нет твоих планов" : "Пока тихо";
      $("emptyState").querySelector("p").textContent = state.filter === "past" ? "Когда мероприятие закончится, здесь появятся его итоги, выступавшие и рекомендации." : state.filter === "mine" ? "Запишись на событие — и оно появится здесь." : "Новых событий пока нет. Загляни сюда чуть позже — афиша обновляется.";
      return;
    }
    list.innerHTML = events.map((event) => `
      <article class="event-card" data-id="${Number(event.id)}" tabindex="0" role="button" aria-label="Подробнее: ${esc(event.title)}">
        <div class="event-cover">
          ${event.poster_url ? `<img loading="lazy" src="${esc(event.poster_url)}" alt="">` : `<span class="cover-fallback">✳</span>`}
          <span class="date-chip">${shortDate(event.starts_at)}</span>
          ${event.is_past ? `<span class="registered-chip past-chip">ИТОГИ</span>` : event.is_registered ? `<span class="registered-chip">Я ИДУ ✓</span>` : ""}
        </div>
        <div class="event-body">
          <div class="event-meta"><span class="place">⌖ ${esc(event.location)}</span><span>${event.is_past ? "завершилось" : formatTime(event.starts_at)}</span></div>
          <h3>${esc(event.title)}</h3>
          <p class="event-desc">${esc(event.description)}</p>
          <div class="card-bottom"><span class="seats">${event.is_past ? "Архив · итоги и впечатления" : event.capacity ? `👥 ${event.registered}/${event.capacity} мест` : `👥 ${event.registered} ${plural(event.registered, "участник", "участника", "участников")}`}</span><span class="card-link">ПОДРОБНЕЕ ↗</span></div>
        </div>
      </article>`).join("");
    list.querySelectorAll(".event-card").forEach((card) => {
      const open = () => showEvent(Number(card.dataset.id));
      card.addEventListener("click", open);
      card.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } });
    });
  }

  function formatTime(value) {
    const bits = value.split(" ");
    if (bits[1] === "00:00") return "время уточняется";
    return esc(bits[1] || "");
  }

  function plural(number, one, few, many) {
    const n = Math.abs(number) % 100;
    const last = n % 10;
    if (n > 10 && n < 20) return many;
    if (last > 1 && last < 5) return few;
    if (last === 1) return one;
    return many;
  }

  function showEvent(id) {
    const event = [...state.events, ...state.pastEvents].find((item) => item.id === id);
    if (!event) return;
    state.selected = event;
    $("sheetTitle").textContent = event.title;
    $("sheetDate").textContent = formatDate(event.starts_at, event.is_past);
    $("sheetLocation").textContent = event.location;
    $("sheetDescription").textContent = event.description;
    const recap = $("pastRecap");
    recap.hidden = !event.is_past;
    if (event.is_past) {
      $("sheetRecap").textContent = event.recap || "Организаторы ещё готовят итоги этого мероприятия.";
      $("sheetSpeakers").textContent = event.speakers || "Информация о выступавших пока не добавлена.";
      $("sheetRecommendation").textContent = event.recommendation || "Следи за анонсами похожих встреч: там можно узнать о профессии из первых рук, задать вопросы и найти полезные контакты.";
    }
    const imageWrap = $("sheetImageWrap");
    if (event.poster_url) { $("sheetImage").src = event.poster_url; imageWrap.hidden = false; }
    else imageWrap.hidden = true;
    const source = $("sheetSource");
    if (event.registration_url || event.source_url) {
      source.hidden = false;
      source.innerHTML = [event.registration_url ? `<a href="${esc(event.registration_url)}" target="_blank" rel="noopener">Форма организатора ↗</a>` : "", event.source_url ? `<a href="${esc(event.source_url)}" target="_blank" rel="noopener">Источник события ↗</a>` : ""].filter(Boolean).join(" · ");
    } else { source.hidden = true; source.textContent = ""; }
    const button = $("registerButton");
    button.hidden = Boolean(event.is_past);
    button.innerHTML = event.is_registered ? `Отменить запись <span>×</span>` : `Записаться <span>↗</span>`;
    button.disabled = event.capacity && event.registered >= event.capacity && !event.is_registered;
    if (button.disabled) button.innerHTML = "Мест больше нет <span>·</span>";
    $("sheetBackdrop").hidden = false;
    sheet.hidden = false;
    document.body.style.overflow = "hidden";
    tg?.HapticFeedback?.impactOccurred("light");
  }

  function closeEvent() {
    sheet.hidden = true;
    $("sheetBackdrop").hidden = true;
    document.body.style.overflow = "";
    state.selected = null;
  }

  async function loadEvents() {
    $("errorState").hidden = true;
    list.innerHTML = `<div class="skeleton"></div><div class="skeleton"></div>`;
    try {
      const result = await api("/api/events", { method: "GET" });
      state.events = result.events || [];
      state.pastEvents = result.past_events || [];
      $("communityCount").textContent = `🎓 ${result.user_count || 0} ${plural(result.user_count || 0, "студент уже с нами", "студента уже с нами", "студентов уже с нами")}`;
      draw();
    } catch (error) {
      list.innerHTML = "";
      $("eventCount").textContent = "Не удалось загрузить афишу";
      $("errorState").textContent = error.message;
      $("errorState").hidden = false;
    }
  }

  async function toggleRegistration() {
    const event = state.selected;
    if (!event) return;
    if (!tg?.initData) {
      showToast("Для записи открой мини-апп из чата бота в Telegram.");
      return;
    }
    const button = $("registerButton");
    button.disabled = true;
    const action = event.is_registered ? "unregister" : "register";
    try {
      const result = await api(`/api/events/${event.id}/${action}`, { method: "POST", body: "{}" });
      const index = state.events.findIndex((item) => item.id === event.id);
      if (index >= 0) state.events[index] = result.event;
      state.selected = result.event;
      draw();
      showEvent(event.id);
      showToast(action === "register" ? "Ты в списке! До встречи ✨" : "Запись отменена.");
      tg?.HapticFeedback?.notificationOccurred("success");
    } catch (error) {
      showToast(error.message);
      button.disabled = false;
    }
  }

  document.querySelectorAll(".filter").forEach((button) => button.addEventListener("click", () => {
    document.querySelectorAll(".filter").forEach((item) => { item.classList.remove("active"); item.setAttribute("aria-selected", "false"); });
    button.classList.add("active");
    button.setAttribute("aria-selected", "true");
    state.filter = button.dataset.filter;
    draw();
  }));
  $("refreshButton").addEventListener("click", loadEvents);
  $("closeSheet").addEventListener("click", closeEvent);
  $("sheetBackdrop").addEventListener("click", closeEvent);
  $("registerButton").addEventListener("click", toggleRegistration);
  window.addEventListener("keydown", (event) => { if (event.key === "Escape") closeEvent(); });
  loadEvents();
})();
