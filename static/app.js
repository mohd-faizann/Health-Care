const app = document.querySelector("#app");
const toast = document.querySelector("#toast");

const state = {
  token: localStorage.getItem("cf_token") || "",
  user: null,
  stats: {},
  doctors: [],
  appointments: [],
  jobs: [],
  audit: [],
  demoAccounts: [
    { role: "admin", name: "Admin", email: "admin@careflow.local", password: "Admin@123" },
    { role: "doctor", name: "Doctor", email: "meera@careflow.local", password: "Doctor@123" },
    { role: "patient", name: "Patient", email: "patient@careflow.local", password: "Patient@123" },
  ],
  myFeatureResponse: null,
  selectedDoctorId: "",
  selectedDate: tomorrowDate(),
  selectedSlot: "",
  slots: [],
  hold: null,
  authMode: "login",
  search: "",
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function tomorrowDate() {
  const date = new Date();
  date.setDate(date.getDate() + 1);
  return date.toISOString().slice(0, 10);
}

function todayDate() {
  return new Date().toISOString().slice(0, 10);
}

function formatDateTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString([], {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatDate(value) {
  if (!value) return "";
  return value.slice(0, 10);
}

function inputDateTime(value) {
  return String(value || "").slice(0, 16);
}

function showToast(message) {
  toast.textContent = message;
  toast.hidden = false;
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => {
    toast.hidden = true;
  }, 3600);
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const response = await fetch(path, {
    ...options,
    headers,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || "Request failed");
  }
  return data;
}

async function boot() {
  if (!state.token) {
    await loadDemoAccounts();
    renderAuth();
    return;
  }
  try {
    const data = await api("/api/me");
    state.user = data.user;
    await loadDashboard();
    renderShell();
  } catch (error) {
    localStorage.removeItem("cf_token");
    state.token = "";
    state.user = null;
    await loadDemoAccounts();
    renderAuth();
  }
}

async function loadDemoAccounts() {
  try {
    const data = await api("/api/demo-accounts");
    if (data.accounts?.length) {
      state.demoAccounts = data.accounts;
    }
  } catch (error) {
    console.warn("Could not load demo accounts", error);
  }
}

async function loadDashboard() {
  const [stats, doctors, appointments, jobs] = await Promise.all([
    api("/api/stats").catch(() => ({ appointments: 0, pending_jobs: 0, doctors: 0 })),
    api(`/api/doctors${state.search ? `?specialisation=${encodeURIComponent(state.search)}` : ""}`),
    api("/api/appointments"),
    api("/api/notifications"),
  ]);
  state.stats = stats;
  state.doctors = doctors.doctors || [];
  state.appointments = appointments.appointments || [];
  state.jobs = jobs.jobs || [];
  if (!state.selectedDoctorId && state.doctors[0]) {
    state.selectedDoctorId = String(state.doctors[0].id);
  }
  if (state.user?.role === "admin") {
    state.audit = (await api("/api/audit")).audit || [];
  }
  if (state.user?.role === "patient" && state.selectedDoctorId) {
    await loadSlots();
  }
}

async function loadSlots() {
  if (!state.selectedDoctorId || !state.selectedDate) return;
  const data = await api(`/api/slots?doctor_id=${state.selectedDoctorId}&date=${state.selectedDate}`);
  state.slots = data.slots || [];
}

function renderAuth() {
  app.innerHTML = `
    <main class="auth-wrap">
      <section class="auth-title">
        <div class="brand"><span class="mark">CF</span><span>CareFlow Clinic</span></div>
        <h1>CareFlow Clinic</h1>
        <p>Appointment booking, symptom summaries, doctor notes, medication reminders, email queue, and calendar exports in one working submission.</p>
      </section>
      <section class="auth-card">
        <div class="row-between">
          <h2>${state.authMode === "login" ? "Sign in" : "Create patient account"}</h2>
          <button class="ghost" data-auth-toggle>${state.authMode === "login" ? "Register" : "Login"}</button>
        </div>
        <form id="${state.authMode === "login" ? "login-form" : "register-form"}" class="form-grid">
          ${state.authMode === "register" ? `
            <label class="span-2">Name
              <input name="name" autocomplete="name" required>
            </label>
          ` : ""}
          <label class="span-2">Email
            <input name="email" type="email" autocomplete="email" required>
          </label>
          <label class="span-2">Password
            <input name="password" type="password" autocomplete="current-password" minlength="8" required>
          </label>
          <button class="span-2" type="submit">${state.authMode === "login" ? "Sign in" : "Create account"}</button>
        </form>
        <div class="panel">
          <div class="panel-head">
            <h3>Demo accounts</h3>
          </div>
          <div class="grid">
            ${state.demoAccounts.map((account) => demoButton(account.name || account.role, account.email, account.password)).join("")}
          </div>
        </div>
      </section>
    </main>
  `;
}

function demoButton(label, email, password) {
  return `
    <button class="secondary" data-demo-email="${email}" data-demo-password="${password}">
      ${label}: ${email}
    </button>
  `;
}

function renderShell() {
  app.innerHTML = `
    <div class="shell">
      <header class="topbar">
        <div class="brand"><span class="mark">CF</span><span>CareFlow Clinic</span></div>
        <div class="userbar">
          <span>${escapeHtml(state.user.name)}</span>
          <span class="role">${escapeHtml(state.user.role)}</span>
          <button class="secondary" data-refresh>Refresh</button>
          <button class="ghost" data-logout>Logout</button>
        </div>
      </header>
      <main class="main">
        ${renderStats()}
        ${renderMyFeature()}
        ${state.user.role === "patient" ? renderPatient() : ""}
        ${state.user.role === "doctor" ? renderDoctor() : ""}
        ${state.user.role === "admin" ? renderAdmin() : ""}
        ${renderNotifications()}
      </main>
    </div>
  `;
}

function renderStats() {
  return `
    <section class="grid three">
      <div class="stat"><span class="muted">Appointments</span><strong>${state.stats.appointments ?? 0}</strong></div>
      <div class="stat"><span class="muted">Pending jobs</span><strong>${state.stats.pending_jobs ?? 0}</strong></div>
      <div class="stat"><span class="muted">Doctors</span><strong>${state.stats.doctors ?? 0}</strong></div>
    </section>
  `;
}

function renderMyFeature() {
  return `
    <section class="panel">
      <div class="panel-head">
        <h2>Feature connection</h2>
      </div>
      <form id="my-feature-form" class="form-grid">
        <label class="span-2">Your name
          <input name="name" value="${escapeHtml(state.user?.name || "")}" placeholder="Your name">
        </label>
        <label class="span-2">Message
          <input name="message" value="${escapeHtml(state.myFeatureResponse?.received?.message || "")}" placeholder="Connected to the main app">
        </label>
        <button class="span-2" type="submit">Send to main app</button>
      </form>
      ${state.myFeatureResponse ? `<div class="summary-box">${escapeHtml(state.myFeatureResponse.response)}</div>` : ""}
    </section>
  `;
}

function renderPatient() {
  const selectedDoctor = state.doctors.find((doctor) => String(doctor.id) === String(state.selectedDoctorId));
  return `
    <section class="panel">
      <div class="panel-head">
        <div>
          <h2>Book appointment</h2>
          <p class="muted">Selected date: ${escapeHtml(state.selectedDate)}</p>
        </div>
        <form id="doctor-search" class="actions">
          <input name="specialisation" placeholder="Search specialisation" value="${escapeHtml(state.search)}">
          <button type="submit">Search</button>
        </form>
      </div>
      <div class="grid two">
        <div>
          <div class="list">
            ${state.doctors.length ? state.doctors.map(renderDoctorCard).join("") : `<div class="empty">No doctors found.</div>`}
          </div>
        </div>
        <div>
          <div class="panel-head">
            <h3>${selectedDoctor ? escapeHtml(selectedDoctor.name) : "Slots"}</h3>
            <label>Date
              <input data-slot-date type="date" min="${todayDate()}" value="${escapeHtml(state.selectedDate)}">
            </label>
          </div>
          <div class="slot-grid">
            ${state.slots.length ? state.slots.map(renderSlot).join("") : `<div class="empty">No slots available.</div>`}
          </div>
          <form id="hold-form" class="grid">
            <label>Symptoms
              <textarea name="symptoms" placeholder="Fever for two days, sore throat, mild dizziness..." required></textarea>
            </label>
            <button type="submit" ${!state.selectedSlot ? "disabled" : ""}>Hold slot</button>
          </form>
          ${state.hold ? renderHold() : ""}
        </div>
      </div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>My appointments</h2></div>
      <div class="list">
        ${state.appointments.length ? state.appointments.map(renderAppointmentCard).join("") : `<div class="empty">No appointments yet.</div>`}
      </div>
    </section>
  `;
}

function renderDoctorCard(doctor) {
  const selected = String(doctor.id) === String(state.selectedDoctorId);
  return `
    <article class="item">
      <div class="row-between">
        <div>
          <h3>${escapeHtml(doctor.name)}</h3>
          <div class="muted">${escapeHtml(doctor.specialisation)}</div>
        </div>
        <button class="${selected ? "" : "secondary"}" data-select-doctor="${doctor.id}">
          ${selected ? "Selected" : "Select"}
        </button>
      </div>
      <p>${escapeHtml(doctor.bio || "Clinic doctor")}</p>
      <div class="meta">
        <span class="badge">${escapeHtml(doctor.work_start)}-${escapeHtml(doctor.work_end)}</span>
        <span class="badge">${escapeHtml(doctor.slot_duration_minutes)} min</span>
      </div>
    </article>
  `;
}

function renderSlot(slot) {
  const selected = slot.start === state.selectedSlot;
  return `
    <button class="slot ${selected ? "selected" : ""}" data-slot="${escapeHtml(slot.start)}" ${slot.status !== "available" ? "disabled" : ""}>
      ${escapeHtml(slot.start.slice(11, 16))}
      ${slot.status !== "available" ? `<br>${escapeHtml(slot.status)}` : ""}
    </button>
  `;
}

function renderHold() {
  return `
    <div class="item">
      <div class="row-between">
        <div>
          <h3>Slot held until ${formatDateTime(state.hold.expires_at)}</h3>
          <span class="badge ${state.hold.urgency.toLowerCase()}">${escapeHtml(state.hold.urgency)}</span>
          <span class="badge">${escapeHtml(state.hold.llm_provider)}</span>
        </div>
        <button data-confirm-hold="${state.hold.id}">Confirm booking</button>
      </div>
      <div class="summary-box">${escapeHtml(state.hold.pre_visit_summary)}</div>
    </div>
  `;
}

function renderAppointmentCard(appointment) {
  return `
    <article class="item">
      <div class="row-between">
        <div>
          <h3>${escapeHtml(appointment.doctor_name)} with ${escapeHtml(appointment.patient_name)}</h3>
          <div class="muted">${formatDateTime(appointment.slot_start)} - ${escapeHtml(appointment.specialisation)}</div>
        </div>
        <div class="meta">
          <span class="badge status">${escapeHtml(appointment.status)}</span>
          <span class="badge ${String(appointment.pre_visit_urgency).toLowerCase()}">${escapeHtml(appointment.pre_visit_urgency)}</span>
        </div>
      </div>
      <div class="summary-box">${escapeHtml(appointment.pre_visit_summary)}</div>
      ${appointment.post_visit_summary ? `<div class="summary-box">${escapeHtml(appointment.post_visit_summary)}</div>` : ""}
      ${appointment.medications?.length ? `
        <div class="meta">
          ${appointment.medications.map((med) => `<span class="badge">${escapeHtml(med.name)} ${escapeHtml(med.dosage)}</span>`).join("")}
        </div>
      ` : ""}
      ${state.user.role === "patient" ? renderPatientAppointmentActions(appointment) : ""}
    </article>
  `;
}

function renderPatientAppointmentActions(appointment) {
  if (!["booked", "needs_reschedule"].includes(appointment.status)) return "";
  return `
    <form class="actions appointment-action" data-reschedule-form="${appointment.id}">
      <input name="slot_start" type="datetime-local" value="${inputDateTime(appointment.slot_start)}">
      <button class="secondary" type="submit">Reschedule</button>
      <button class="danger" type="button" data-cancel="${appointment.id}">Cancel</button>
    </form>
  `;
}

function renderDoctor() {
  const upcoming = [...state.appointments].sort((a, b) => String(a.slot_start).localeCompare(String(b.slot_start)));
  return `
    <section class="panel">
      <div class="panel-head"><h2>Doctor schedule</h2></div>
      <div class="list">
        ${upcoming.length ? upcoming.map(renderDoctorAppointment).join("") : `<div class="empty">No appointments assigned.</div>`}
      </div>
    </section>
  `;
}

function renderDoctorAppointment(appointment) {
  return `
    <article class="item">
      <div class="row-between">
        <div>
          <h3>${escapeHtml(appointment.patient_name)}</h3>
          <div class="muted">${formatDateTime(appointment.slot_start)}</div>
        </div>
        <div class="meta">
          <span class="badge status">${escapeHtml(appointment.status)}</span>
          <span class="badge ${String(appointment.pre_visit_urgency).toLowerCase()}">${escapeHtml(appointment.pre_visit_urgency)}</span>
        </div>
      </div>
      <div class="summary-box">${escapeHtml(appointment.pre_visit_summary)}</div>
      ${appointment.post_visit_summary ? `<div class="summary-box">${escapeHtml(appointment.post_visit_summary)}</div>` : ""}
      ${appointment.status !== "cancelled" ? `
        <form class="form-grid visit-form" data-visit-form="${appointment.id}">
          <label class="span-2">Clinical notes
            <textarea name="notes" required>${escapeHtml(appointment.post_visit_notes || "")}</textarea>
          </label>
          <label class="span-2">Prescription
            <textarea name="prescription">${escapeHtml(appointment.prescription || "")}</textarea>
          </label>
          <label>Medication
            <input name="med_name" placeholder="Medicine name">
          </label>
          <label>Dosage
            <input name="med_dosage" placeholder="500 mg">
          </label>
          <label>Frequency per day
            <input name="med_frequency" type="number" min="1" max="6" value="2">
          </label>
          <label>Duration days
            <input name="med_duration" type="number" min="1" max="180" value="5">
          </label>
          <label>Start date
            <input name="med_start" type="date" value="${todayDate()}">
          </label>
          <label>Instructions
            <input name="med_instructions" placeholder="After meals">
          </label>
          <button class="span-2" type="submit">Save visit</button>
        </form>
      ` : ""}
    </article>
  `;
}

function renderAdmin() {
  return `
    <section class="panel">
      <div class="panel-head">
        <h2>Doctor management</h2>
        <button data-run-jobs class="secondary">Run due jobs</button>
      </div>
      <form id="doctor-form" class="form-grid">
        <label>Name
          <input name="name" required>
        </label>
        <label>Email
          <input name="email" type="email" required>
        </label>
        <label>Password
          <input name="password" value="Doctor@123" minlength="8" required>
        </label>
        <label>Specialisation
          <input name="specialisation" required>
        </label>
        <label>Work start
          <input name="work_start" type="time" value="09:00">
        </label>
        <label>Work end
          <input name="work_end" type="time" value="17:00">
        </label>
        <label>Slot duration
          <input name="slot_duration_minutes" type="number" min="10" max="120" value="30">
        </label>
        <label>Timezone
          <input name="timezone" value="Asia/Kolkata">
        </label>
        <label class="span-2">Bio
          <input name="bio" placeholder="Clinical focus">
        </label>
        <button class="span-2" type="submit">Create doctor</button>
      </form>
      <div class="list">
        ${state.doctors.map(renderAdminDoctor).join("")}
      </div>
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Appointments</h2></div>
      ${renderAppointmentTable()}
    </section>
    <section class="panel">
      <div class="panel-head"><h2>Audit log</h2></div>
      ${renderAuditTable()}
    </section>
  `;
}

function renderAdminDoctor(doctor) {
  return `
    <article class="item">
      <div class="row-between">
        <div>
          <h3>${escapeHtml(doctor.name)}</h3>
          <div class="muted">${escapeHtml(doctor.specialisation)} - ${escapeHtml(doctor.email)}</div>
        </div>
        <span class="badge">${escapeHtml(doctor.work_start)}-${escapeHtml(doctor.work_end)}</span>
      </div>
      <form class="actions leave-form" data-leave-form="${doctor.id}">
        <input name="leave_date" type="date" min="${todayDate()}" required>
        <input name="reason" placeholder="Leave reason">
        <button class="secondary" type="submit">Mark leave</button>
      </form>
    </article>
  `;
}

function renderAppointmentTable() {
  if (!state.appointments.length) return `<div class="empty">No appointments yet.</div>`;
  return `
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Patient</th>
            <th>Doctor</th>
            <th>Status</th>
            <th>Urgency</th>
          </tr>
        </thead>
        <tbody>
          ${state.appointments.map((appointment) => `
            <tr>
              <td>${formatDateTime(appointment.slot_start)}</td>
              <td>${escapeHtml(appointment.patient_name)}</td>
              <td>${escapeHtml(appointment.doctor_name)}</td>
              <td>${escapeHtml(appointment.status)}</td>
              <td>${escapeHtml(appointment.pre_visit_urgency)}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
}

function renderNotifications() {
  return `
    <section class="panel">
      <div class="panel-head"><h2>Notification queue</h2></div>
      ${state.jobs.length ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Type</th>
                <th>Channel</th>
                <th>Status</th>
                <th>Attempts</th>
                <th>Run at</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              ${state.jobs.slice(0, 15).map((job) => `
                <tr>
                  <td>${job.id}</td>
                  <td>${escapeHtml(job.type)}</td>
                  <td>${escapeHtml(job.channel)}</td>
                  <td>${escapeHtml(job.status)}</td>
                  <td>${escapeHtml(job.attempts)}/${escapeHtml(job.max_attempts)}</td>
                  <td>${formatDateTime(job.run_at)}</td>
                  <td>${escapeHtml(job.last_error || "")}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      ` : `<div class="empty">No notification jobs yet.</div>`}
    </section>
  `;
}

function renderAuditTable() {
  if (!state.audit.length) return `<div class="empty">No audit entries yet.</div>`;
  return `
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Actor</th>
            <th>Action</th>
            <th>Entity</th>
          </tr>
        </thead>
        <tbody>
          ${state.audit.slice(0, 20).map((row) => `
            <tr>
              <td>${formatDateTime(row.created_at)}</td>
              <td>${escapeHtml(row.actor_name || "system")}</td>
              <td>${escapeHtml(row.action)}</td>
              <td>${escapeHtml(row.entity_type)} #${escapeHtml(row.entity_id)}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  `;
}

async function refresh() {
  await loadDashboard();
  renderShell();
}

app.addEventListener("click", async (event) => {
  const target = event.target.closest("button");
  if (!target) return;
  try {
    if (target.matches("[data-auth-toggle]")) {
      state.authMode = state.authMode === "login" ? "register" : "login";
      renderAuth();
    }
    if (target.matches("[data-demo-email]")) {
      await login(target.dataset.demoEmail, target.dataset.demoPassword);
    }
    if (target.matches("[data-logout]")) {
      await api("/api/auth/logout", { method: "POST" }).catch(() => null);
      localStorage.removeItem("cf_token");
      state.token = "";
      state.user = null;
      renderAuth();
    }
    if (target.matches("[data-refresh]")) {
      await refresh();
      showToast("Dashboard refreshed");
    }
    if (target.matches("[data-select-doctor]")) {
      state.selectedDoctorId = target.dataset.selectDoctor;
      state.selectedSlot = "";
      state.hold = null;
      await loadSlots();
      renderShell();
    }
    if (target.matches("[data-slot]")) {
      state.selectedSlot = target.dataset.slot;
      state.hold = null;
      renderShell();
    }
    if (target.matches("[data-confirm-hold]")) {
      const data = await api(`/api/holds/${target.dataset.confirmHold}/confirm`, { method: "POST" });
      state.hold = null;
      state.selectedSlot = "";
      await loadDashboard();
      renderShell();
      showToast(`Booked appointment #${data.appointment.id}`);
    }
    if (target.matches("[data-cancel]")) {
      const reason = window.prompt("Cancellation reason", "Patient requested cancellation") || "Cancelled";
      await api(`/api/appointments/${target.dataset.cancel}/cancel`, { method: "POST", body: { reason } });
      await refresh();
      showToast("Appointment cancelled");
    }
    if (target.matches("[data-run-jobs]")) {
      const data = await api("/api/jobs/run", { method: "POST" });
      await refresh();
      showToast(`Processed ${data.processed} jobs`);
    }
  } catch (error) {
    showToast(error.message);
  }
});

app.addEventListener("change", async (event) => {
  const target = event.target;
  if (target.matches("[data-slot-date]")) {
    state.selectedDate = target.value;
    state.selectedSlot = "";
    state.hold = null;
    try {
      await loadSlots();
      renderShell();
    } catch (error) {
      showToast(error.message);
    }
  }
});

app.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const values = Object.fromEntries(new FormData(form).entries());
  try {
    if (form.id === "login-form") {
      await login(values.email, values.password);
    }
    if (form.id === "register-form") {
      const data = await api("/api/auth/register", { method: "POST", body: values });
      state.token = data.token;
      state.user = data.user;
      localStorage.setItem("cf_token", state.token);
      await loadDashboard();
      renderShell();
    }
    if (form.id === "doctor-search") {
      state.search = values.specialisation || "";
      state.selectedDoctorId = "";
      state.selectedSlot = "";
      state.hold = null;
      await refresh();
    }
    if (form.id === "my-feature-form") {
      const data = await api("/api/my-feature", { method: "POST", body: values });
      state.myFeatureResponse = data;
      renderShell();
      showToast("Feature connected");
    }
    if (form.id === "hold-form") {
      if (!state.selectedSlot) throw new Error("Choose a slot first");
      const data = await api("/api/holds", {
        method: "POST",
        body: {
          doctor_id: Number(state.selectedDoctorId),
          slot_start: state.selectedSlot,
          symptoms: values.symptoms,
        },
      });
      state.hold = data.hold;
      await loadSlots();
      renderShell();
      showToast("Slot held");
    }
    if (form.id === "doctor-form") {
      await api("/api/doctors", {
        method: "POST",
        body: {
          ...values,
          slot_duration_minutes: Number(values.slot_duration_minutes),
          working_days: [0, 1, 2, 3, 4],
        },
      });
      await refresh();
      showToast("Doctor created");
    }
    if (form.matches("[data-leave-form]")) {
      await api(`/api/doctors/${form.dataset.leaveForm}/leaves`, {
        method: "POST",
        body: values,
      });
      await refresh();
      showToast("Leave recorded");
    }
    if (form.matches("[data-reschedule-form]")) {
      await api(`/api/appointments/${form.dataset.rescheduleForm}/reschedule`, {
        method: "POST",
        body: { slot_start: values.slot_start },
      });
      await refresh();
      showToast("Appointment rescheduled");
    }
    if (form.matches("[data-visit-form]")) {
      const medication = values.med_name
        ? [{
            name: values.med_name,
            dosage: values.med_dosage,
            frequency_per_day: Number(values.med_frequency || 1),
            duration_days: Number(values.med_duration || 1),
            start_date: values.med_start || todayDate(),
            instructions: values.med_instructions,
          }]
        : [];
      await api(`/api/appointments/${form.dataset.visitForm}/visit-notes`, {
        method: "POST",
        body: {
          notes: values.notes,
          prescription: values.prescription,
          medications: medication,
        },
      });
      await refresh();
      showToast("Visit saved");
    }
  } catch (error) {
    showToast(error.message);
  }
});

async function login(email, password) {
  const data = await api("/api/auth/login", { method: "POST", body: { email, password } });
  state.token = data.token;
  state.user = data.user;
  localStorage.setItem("cf_token", state.token);
  await loadDashboard();
  renderShell();
}

boot();
