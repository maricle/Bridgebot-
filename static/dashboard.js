let chartDia = null, chartProd = null;
let _modoHistorial = 'tel';
let _currentUserId = null;
let _currentPausado = false;
let _archivosData  = [];
let _recientesOffset = 0;
const _RECIENTES_LIMITE = 20;
let _canalFiltro = '';
let _currentCanal = '';

// ── UTILS ─────────────────────────────────────────────────────────────────────
function hoy() { return new Date().toISOString().split('T')[0]; }
function haceDias(n) {
  const d = new Date(); d.setDate(d.getDate() - n);
  return d.toISOString().split('T')[0];
}
function escHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}
function autoResize(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 140) + 'px';
}
function canalBadge(canal) {
  if (canal === 'whatsapp')  return '<span class="badge wa">WA</span>';
  if (canal === 'instagram') return '<span class="badge ig">IG</span>';
  return '';
}
function puedeResponder(canal) {
  return canal === 'whatsapp' || canal === 'instagram';
}
const _ARCHIVO_RE = /^\[Archivo recibido: (\w+)\] (\/archivos\/\d+\/descargar)$/;

function renderContenidoMensaje(contenido) {
  const m = _ARCHIVO_RE.exec(contenido);
  if (!m) return escHtml(contenido);
  const [, tipo, url] = m;
  return `📎 Archivo recibido (${escHtml(tipo)}) — <a class="dl-btn" href="${url}" target="_blank">Descargar</a>`;
}

function renderConversacion(historial) {
  if (!historial.length) return '<span class="empty">Sin mensajes registrados.</span>';
  return historial.map(m => `
    <div class="msg ${m.rol}">
      ${renderContenidoMensaje(m.contenido)}
      <div class="msg-meta">${m.creado_en || ''}${m.rol === 'assistant' ? ' <span class="check-sent">✓</span>' : ''}</div>
    </div>`).join('');
}
function renderClienteInfo(c, userId, pausado) {
  return `
    <div class="cliente-info">
      <div class="ci-avatar"><i class="fas fa-user"></i></div>
      <div class="ci-item"><div class="ci-label">Nombre</div><div class="ci-val">${escHtml(c.nombre || '—')}</div></div>
      <div class="ci-item"><div class="ci-label">Teléfono</div><div class="ci-val">${escHtml(c.telefono || userId)}</div></div>
      <div class="ci-item"><div class="ci-label">Email</div><div class="ci-val">${escHtml(c.email || '—')}</div></div>
      <div class="ci-item"><div class="ci-label">Canal</div><div class="ci-val">${escHtml(c.canal || '—')}</div></div>
      <button class="btn-toggle-pausa ${pausado ? 'pausado' : 'activo'}" id="btn-pausa" onclick="togglePausa()">
        ${pausado ? '▶ Reanudar bot' : '⏸ Pausar bot'}
      </button>
      <button class="btn-derivar" id="btn-derivar" onclick="abrirDerivar()">↪ Derivar</button>
    </div>
    <div class="derivar-form" id="derivar-form" style="display:none">
      <select id="derivar-motivo"></select>
      <input type="text" id="derivar-nota" maxlength="1000" placeholder="Nota para el equipo (opcional)">
      <button class="btn-derivar-ok" onclick="confirmarDerivar()">Derivar</button>
      <button class="btn-derivar-cancelar" onclick="cerrarDerivar()">Cancelar</button>
      <span class="derivar-estado" id="derivar-estado"></span>
    </div>`;
}
let _motivosDerivacion = null;
async function abrirDerivar() {
  const form = document.getElementById('derivar-form');
  const sel = document.getElementById('derivar-motivo');
  if (!form || !sel) return;
  try {
    if (!_motivosDerivacion) {
      const res = await fetch('/derivaciones?estado=resuelta');
      _motivosDerivacion = (await res.json()).motivos || {};
    }
  } catch (e) { _motivosDerivacion = { otro: 'Otro' }; }
  sel.innerHTML = Object.entries(_motivosDerivacion)
    .map(([k, v]) => `<option value="${escHtml(k)}">${escHtml(v)}</option>`).join('');
  document.getElementById('derivar-estado').textContent = '';
  form.style.display = 'flex';
}
function cerrarDerivar() {
  const form = document.getElementById('derivar-form');
  if (form) form.style.display = 'none';
}
async function confirmarDerivar() {
  if (!_currentUserId) return;
  const estado = document.getElementById('derivar-estado');
  const motivo = document.getElementById('derivar-motivo').value;
  const nota = document.getElementById('derivar-nota').value.trim();
  estado.textContent = 'Derivando...';
  try {
    const d = await _postConfig(`/usuario/${encodeURIComponent(_currentUserId)}/derivar`, { motivo, nota });
    estado.textContent = d.nueva
      ? '✓ Derivado. Se crea el lead en Odoo y se avisa al equipo (al cliente no se le manda nada).'
      : 'Ya tenía una derivación abierta: quedó pausado, no se creó otra.';
    _currentPausado = true;
    const btn = document.getElementById('btn-pausa');
    if (btn) { btn.className = 'btn-toggle-pausa pausado'; btn.textContent = '▶ Reanudar bot'; }
    if (typeof actualizarBadgeDerivados === 'function') actualizarBadgeDerivados();
    setTimeout(cerrarDerivar, 3500);
  } catch (e) {
    estado.textContent = 'No se pudo derivar: ' + e.message;
  }
}
function mostrarConversacion(d) {
  _currentUserId = d.user_id;
  _currentPausado = !!d.pausado;
  const c = d.cliente;
  _currentCanal = c.canal || '';
  document.getElementById('resultado-historial').innerHTML =
    renderClienteInfo(c, d.user_id, _currentPausado) +
    `<div class="conversacion" id="conv-box">${renderConversacion(d.historial)}</div>`;
  const box = document.getElementById('conv-box');
  if (box) box.scrollTop = box.scrollHeight;
  const puedeResp = puedeResponder(_currentCanal);
  document.getElementById('reply-box').style.display = puedeResp ? 'flex' : 'none';
  if (puedeResp) {
    document.getElementById('reply-texto').placeholder =
      _currentCanal === 'instagram' ? 'Escribir respuesta por Instagram...' : 'Escribir respuesta por WhatsApp...';
  }
  document.getElementById('reply-texto').value = '';
}
async function togglePausa() {
  if (!_currentUserId) return;
  const accion = _currentPausado ? 'reanudar' : 'pausar';
  try {
    const res = await fetch(`/usuario/${encodeURIComponent(_currentUserId)}/${accion}`, { method: 'POST' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    _currentPausado = !_currentPausado;
    const btn = document.getElementById('btn-pausa');
    if (btn) {
      btn.className = `btn-toggle-pausa ${_currentPausado ? 'pausado' : 'activo'}`;
      btn.textContent = _currentPausado ? '▶ Reanudar bot' : '⏸ Pausar bot';
    }
  } catch (e) {
    alert('No se pudo cambiar el estado del bot: ' + e.message);
  }
}

// ── TABS ──────────────────────────────────────────────────────────────────────
const _TAB_TITULOS = {
  analytics: 'Analytics', historial: 'Conversaciones', derivados: 'Derivados', archivos: 'Archivos',
  config: 'Configuración · General', whatsapp: 'Configuración · WhatsApp',
  instagram: 'Configuración · Instagram', webhooks: 'Configuración · Webhooks', clientes: 'Clientes',
};
// Pestañas que viven dentro del submenú de Configuración.
const _SUBTABS_CONFIG = ['config', 'whatsapp', 'instagram', 'webhooks'];

function switchTab(tab) {
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('#accordionSidebar .nav-item').forEach(li => li.classList.remove('active'));
  document.querySelectorAll('#submenu-config .collapse-item').forEach(a => a.classList.remove('active'));
  document.getElementById('panel-' + tab).classList.add('active');
  const enConfig = _SUBTABS_CONFIG.includes(tab);
  document.getElementById('navitem-' + (enConfig ? 'config' : tab)).classList.add('active');
  document.getElementById('submenu-config').classList.toggle('show', enConfig);
  if (enConfig) document.getElementById('subitem-' + tab).classList.add('active');
  document.getElementById('page-heading').textContent = _TAB_TITULOS[tab] || '';
  document.getElementById('filtro-analytics').style.display = tab === 'analytics' ? 'flex' : 'none';
  if (tab === 'archivos') cargarArchivos();
  if (tab === 'historial') { cargarHistorialReciente(true); cargarDuplicados(); }
  if (tab === 'config') cargarConfiguracionTab();
  if (tab === 'whatsapp' || tab === 'instagram' || tab === 'webhooks') cargarCanales('panel-' + tab);
  if (tab === 'webhooks') pintarUrlsWebhooks();
  if (tab === 'clientes') cargarClientesOdoo(true);
  if (tab === 'derivados') cargarDerivados();
}

// ── ANALYTICS ─────────────────────────────────────────────────────────────────
async function cargarAnalytics() {
  const desde = document.getElementById('desde').value;
  const hasta  = document.getElementById('hasta').value;
  document.getElementById('estado-analytics').textContent = 'Cargando...';
  try {
    const res = await fetch(`/analytics?desde=${desde}&hasta=${hasta}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();

    document.getElementById('estado-analytics').textContent = `Período: ${desde} → ${hasta}`;
    document.getElementById('c-total').textContent     = d.total_clientes;
    document.getElementById('c-pct').textContent       = d.precio.porcentaje + '%';
    document.getElementById('c-precio-n').textContent  = d.precio.cantidad + ' clientes';
    document.getElementById('c-leads').textContent     = d.total_leads;
    const conv = d.total_clientes
      ? Math.round(d.total_leads / d.total_clientes * 100) + '%' : '—';
    document.getElementById('c-conv').textContent = conv + ' de conversión';

    if (chartDia) chartDia.destroy();
    chartDia = new Chart(document.getElementById('chartDia'), {
      type: 'bar',
      data: {
        labels: d.clientes_por_dia.map(x => x.dia),
        datasets: [{ label: 'Clientes', data: d.clientes_por_dia.map(x => x.total),
          backgroundColor: 'rgba(79,70,229,.25)', borderColor: '#4f46e5',
          borderWidth: 2, borderRadius: 5 }]
      },
      options: { responsive: true, plugins: { legend: { display: false } },
        scales: { y: { beginAtZero: true, ticks: { stepSize: 1, precision: 0 } },
                  x: { ticks: { maxRotation: 45 } } } }
    });

    const prods = d.productos.slice(0, 12);
    if (chartProd) chartProd.destroy();
    chartProd = new Chart(document.getElementById('chartProd'), {
      type: 'bar',
      data: {
        labels: prods.map(x => x.producto),
        datasets: [{ label: 'Clientes', data: prods.map(x => x.clientes),
          backgroundColor: 'rgba(16,185,129,.25)', borderColor: '#10b981',
          borderWidth: 2, borderRadius: 5 }]
      },
      options: { indexAxis: 'y', responsive: true, plugins: { legend: { display: false } },
        scales: { x: { beginAtZero: true, ticks: { stepSize: 1, precision: 0 } } } }
    });
  } catch (e) {
    document.getElementById('estado-analytics').textContent = 'Error: ' + e.message;
  }
}

// ── HISTORIAL ─────────────────────────────────────────────────────────────────
function setMode(modo) {
  _modoHistorial = modo;
  document.getElementById('mode-tel').classList.toggle('active', modo === 'tel');
  document.getElementById('mode-txt').classList.toggle('active', modo === 'txt');
  document.getElementById('input-telefono').style.display  = modo === 'tel' ? '' : 'none';
  document.getElementById('input-contenido').style.display = modo === 'txt' ? '' : 'none';
  document.getElementById('estado-historial').textContent = '';
  document.getElementById('lista-resultados').style.display = 'none';
  document.getElementById('lista-resultados').innerHTML = '';
  document.getElementById('resultado-historial').innerHTML = '';
  document.getElementById('reply-box').style.display = 'none';
}

function ejecutarBusqueda() {
  if (_modoHistorial === 'tel') buscarHistorial();
  else buscarContenido();
}

async function buscarHistorial() {
  const tel = document.getElementById('input-telefono').value.trim();
  if (!tel) return;
  const estado = document.getElementById('estado-historial');
  const lista  = document.getElementById('lista-resultados');
  if (tel.replace(/\D/g, '').length < 3) {
    estado.textContent = 'Ingresá al menos 3 dígitos del número.';
    return;
  }
  estado.textContent = 'Buscando...';
  lista.style.display = 'none';
  lista.innerHTML = '';
  document.getElementById('resultado-historial').innerHTML = '';
  document.getElementById('reply-box').style.display = 'none';
  document.getElementById('lista-recientes').innerHTML = '';
  document.getElementById('btn-cargar-mas').style.display = 'none';
  try {
    const res = await fetch(`/buscar-telefono?q=${encodeURIComponent(tel)}`);
    if (!res.ok) throw new Error((await res.json()).detail || res.status);
    const data = await res.json();
    if (!data.length) {
      estado.textContent = `No hay conversaciones con un número que contenga "${tel}".`;
      return;
    }
    lista.style.display = 'block';
    lista.innerHTML = '<div class="resultados-lista">' + data.map(renderResultadoCard).join('') + '</div>';
    // Abre la primera coincidencia (la más reciente) y deja la lista para elegir otra.
    await cargarConversacionDirecta(data[0].ig_user_id);
    estado.textContent = data.length === 1
      ? `1 conversación con "${tel}" en el número.`
      : `${data.length} conversaciones con "${tel}" en el número. Mostrando la más reciente; hacé clic en otra para verla.`;
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
}

function renderResultadoCard(r) {
  const preview = renderContenidoMensaje(r.ultimo_texto || '').replace(/<[^>]+>/g, '').trim();
  const check = r.ultimo_rol === 'assistant' ? '<span class="check-sent">✓</span> ' : '';
  return `
    <div class="resultado-card${esNoLeido(r) ? ' no-leido' : ''}" data-user="${escHtml(r.ig_user_id)}" onclick='cargarConversacionDirecta(${JSON.stringify(r.ig_user_id)})'>
      <div class="rc-avatar"><i class="fas fa-user"></i></div>
      <div class="rc-body">
        <div class="rc-top">
          <span class="rc-nombre">${escHtml(r.nombre || r.telefono || r.ig_user_id || '—')}</span>
          ${canalBadge(r.canal)}
          <span class="rc-fecha">${(r.ultimo_mensaje || '').substring(0, 16).replace('T', ' ')}</span>
        </div>
        <div class="rc-preview">${check}${escHtml(preview || 'Sin mensajes')}</div>
      </div>
    </div>`;
}

async function buscarContenido() {
  const q = document.getElementById('input-contenido').value.trim();
  if (!q) return;
  const estado = document.getElementById('estado-historial');
  const lista  = document.getElementById('lista-resultados');
  estado.textContent = 'Buscando...';
  lista.style.display = 'none';
  document.getElementById('lista-recientes').innerHTML = '';
  document.getElementById('btn-cargar-mas').style.display = 'none';
  document.getElementById('resultado-historial').innerHTML = '';
  document.getElementById('reply-box').style.display = 'none';
  try {
    const res = await fetch(`/buscar-contenido?q=${encodeURIComponent(q)}`);
    const data = await res.json();
    if (!data.length) {
      estado.textContent = `Sin conversaciones con "${q}".`;
      return;
    }
    estado.textContent = `${data.length} conversación(es) con "${q}". Hacé clic para ver.`;
    lista.style.display = 'block';
    lista.innerHTML = '<div class="resultados-lista">' + data.map(renderResultadoCard).join('') + '</div>';
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
}

function setCanalFiltro(canal) {
  _canalFiltro = canal;
  document.querySelectorAll('.canal-filtro-btn').forEach(b => b.classList.toggle('active', b.dataset.canal === canal));
  cargarHistorialReciente(true);
}

async function cargarHistorialReciente(reset) {
  if (reset) {
    _recientesOffset = 0;
    document.getElementById('estado-historial').textContent = '';
    document.getElementById('lista-resultados').style.display = 'none';
    document.getElementById('lista-resultados').innerHTML = '';
    document.getElementById('resultado-historial').innerHTML = '';
    document.getElementById('reply-box').style.display = 'none';
    document.getElementById('lista-recientes').innerHTML = '<div class="resultados-lista" id="recientes-grid"></div>';
  }
  const btnMas = document.getElementById('btn-cargar-mas');
  try {
    const res = await fetch(`/historial-reciente?limite=${_RECIENTES_LIMITE}&offset=${_recientesOffset}&canal=${_canalFiltro}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (reset && !data.length) {
      document.getElementById('lista-recientes').innerHTML = '<span class="empty">Todavía no hay conversaciones.</span>';
      btnMas.style.display = 'none';
      return;
    }
    data.forEach(r => { _ultimoPorUsuario[r.ig_user_id] = r.ultimo_mensaje || ''; });
    document.getElementById('recientes-grid').insertAdjacentHTML('beforeend', data.map(renderResultadoCard).join(''));
    _recientesOffset += data.length;
    btnMas.style.display = data.length === _RECIENTES_LIMITE ? 'block' : 'none';
  } catch (e) {
    document.getElementById('estado-historial').textContent = 'Error: ' + e.message;
  }
}

async function cargarConversacionDirecta(userId) {
  const estado = document.getElementById('estado-historial');
  estado.textContent = 'Cargando conversación...';
  try {
    const res = await fetch(`/conversacion/${encodeURIComponent(userId)}`);
    const d = await res.json();
    estado.textContent = '';
    mostrarConversacion(d);
    marcarLeido(userId, d.historial);
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
}

async function enviarRespuesta() {
  const texto = document.getElementById('reply-texto').value.trim();
  if (!texto || !_currentUserId) return;
  const btn = document.getElementById('btn-send');
  btn.disabled = true;
  btn.textContent = 'Enviando...';
  try {
    const res = await fetch('/responder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id: _currentUserId, mensaje: texto, canal: _currentCanal }),
    });
    if (!res.ok) {
      const err = await res.json();
      alert('Error: ' + (err.detail || res.status));
      return;
    }
    const box = document.getElementById('conv-box');
    if (box) {
      const div = document.createElement('div');
      div.className = 'msg assistant';
      div.innerHTML = escHtml(texto) + '<div class="msg-meta">ahora</div>';
      box.appendChild(div);
      box.scrollTop = box.scrollHeight;
    }
    document.getElementById('reply-texto').value = '';
    document.getElementById('reply-texto').style.height = 'auto';
  } catch (e) {
    alert('Error: ' + e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Enviar';
  }
}

// ── ARCHIVOS ──────────────────────────────────────────────────────────────────
async function cargarArchivos() {
  const estado = document.getElementById('estado-archivos');
  estado.textContent = 'Cargando archivos...';
  try {
    const res = await fetch('/archivos');
    _archivosData = await res.json();
    filtrarArchivos();
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
    document.getElementById('tabla-archivos').innerHTML =
      '<tr><td colspan="6" class="empty">Error cargando datos.</td></tr>';
  }
}

function filtrarArchivos() {
  const filtro = (document.getElementById('filtro-tel-archivos').value || '').trim();
  const estado = document.getElementById('estado-archivos');
  const tbody  = document.getElementById('tabla-archivos');

  const datos = filtro
    ? _archivosData.filter(a => (a.telefono || a.ig_user_id || '').includes(filtro))
    : _archivosData;

  if (!datos.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty">${
      filtro ? 'Sin archivos para ese teléfono.' : 'No hay archivos recibidos.'
    }</td></tr>`;
    estado.textContent = filtro ? `0 resultados para "${filtro}"` : '';
    return;
  }

  estado.textContent = `${datos.length} archivo(s)${filtro ? ` para "${filtro}"` : ''}.`;
  tbody.innerHTML = datos.map(a => {
    const tipoBadge = /image|foto|imagen/.test(a.tipo) ? `<span class="badge img">${a.tipo}</span>`
                    : /audio/.test(a.tipo)             ? `<span class="badge audio">${a.tipo}</span>`
                    :                                    `<span class="badge doc">${a.tipo}</span>`;
    const accion = (a.media_id || a.url)
      ? `<a class="dl-btn" href="/archivos/${a.id}/descargar">Descargar</a>`
      : `<span class="no-url">—</span>`;
    return `<tr>
      <td>${(a.creado_en || '').replace('T', ' ').substring(0, 16)}</td>
      <td>${canalBadge(a.canal)}</td>
      <td>${tipoBadge}</td>
      <td>${escHtml(a.nombre || '—')}</td>
      <td style="font-size:.82rem;color:var(--muted)">${escHtml(a.telefono || a.ig_user_id || '—')}</td>
      <td>${accion}</td>
    </tr>`;
  }).join('');
}

// ── BRANDING ──────────────────────────────────────────────────────────────────
async function cargarBranding() {
  try {
    const res = await fetch('/dashboard-config');
    if (!res.ok) return;
    const d = await res.json();
    if (d.nombre) {
      document.getElementById('page-title').textContent = `BridgeBot Dashboard — ${d.nombre}`;
      document.getElementById('app-title').textContent = d.nombre;
    }
    if (d.color) {
      document.documentElement.style.setProperty('--accent', d.color);
    }
  } catch (e) { /* mantiene los valores por defecto */ }
}

// ── CONFIGURACIÓN ─────────────────────────────────────────────────────────────
let _knowledgeCache = {};

function _pedirApiKey() {
  const key = prompt('Ingresá la API key (BRIDGE_API_KEY) para ver o guardar la configuración:');
  if (key) localStorage.setItem('bridgebot_api_key', key);
  return key;
}

// Llama a un endpoint protegido con la API key guardada; si falta o es inválida, la pide.
async function _fetchConClave(url, opciones = {}) {
  let key = localStorage.getItem('bridgebot_api_key');
  if (!key) key = _pedirApiKey();
  if (!key) throw new Error('Se necesita la API key');

  const intentar = (k) => fetch(url, {
    ...opciones,
    headers: { ...(opciones.headers || {}), 'X-Api-Key': k },
  });

  let res = await intentar(key);
  if (res.status === 401) {
    localStorage.removeItem('bridgebot_api_key');
    key = _pedirApiKey();
    if (!key) throw new Error('Se necesita la API key');
    res = await intentar(key);
  }
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function _postConfig(url, body) {
  return _fetchConClave(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

async function cargarConfiguracionTab() {
  const estadoVars = document.getElementById('estado-config-vars');
  estadoVars.textContent = '';
  try {
    const res = await fetch('/config');
    const d = await res.json();
    document.getElementById('cfg-nombre-negocio').value = d.NOMBRE_NEGOCIO || '';
    document.getElementById('cfg-saludo').value = d.SALUDO_BIENVENIDA || '';
    document.getElementById('cfg-alias').value = d.ALIAS_TRANSFERENCIA || '';
    document.getElementById('cfg-color').value = d.DASHBOARD_COLOR || '#4f46e5';
    document.getElementById('cfg-auto-respuesta').checked = !!d.AUTO_RESPUESTA;
  } catch (e) {
    estadoVars.textContent = 'Error cargando: ' + e.message;
  }

  const estadoKnowledge = document.getElementById('estado-config-knowledge');
  document.getElementById('cfg-knowledge-texto').value = 'Cargando...';
  try {
    _knowledgeCache = await _fetchConClave('/config/knowledge');
    cambiarArchivoKnowledge();
  } catch (e) {
    estadoKnowledge.textContent = 'Error cargando: ' + e.message;
  }
}

function cambiarArchivoKnowledge() {
  const archivo = document.getElementById('cfg-archivo').value;
  document.getElementById('cfg-knowledge-texto').value = _knowledgeCache[archivo] || '';
  document.getElementById('estado-config-knowledge').textContent = '';
}

async function guardarConfiguracion() {
  const estado = document.getElementById('estado-config-vars');
  estado.textContent = 'Guardando...';
  try {
    await _postConfig('/config', {
      NOMBRE_NEGOCIO: document.getElementById('cfg-nombre-negocio').value.trim(),
      SALUDO_BIENVENIDA: document.getElementById('cfg-saludo').value.trim(),
      ALIAS_TRANSFERENCIA: document.getElementById('cfg-alias').value.trim(),
      DASHBOARD_COLOR: document.getElementById('cfg-color').value,
      AUTO_RESPUESTA: document.getElementById('cfg-auto-respuesta').checked,
    });
    estado.textContent = 'Guardado ✓';
    cargarBranding();
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
}

async function guardarKnowledge() {
  const archivo = document.getElementById('cfg-archivo').value;
  const contenido = document.getElementById('cfg-knowledge-texto').value;
  const estado = document.getElementById('estado-config-knowledge');
  estado.textContent = 'Guardando...';
  try {
    await _postConfig(`/config/knowledge/${encodeURIComponent(archivo)}`, { contenido });
    _knowledgeCache[archivo] = contenido;
    estado.textContent = 'Guardado ✓';
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
}

// ── CANALES (WhatsApp / Instagram / conexión con Meta) ─────────────────────────
const _CANAL_ETIQUETAS = {
  WA_ACCESS_TOKEN: 'Token de acceso',
  WA_PHONE_ID: 'ID del número (Phone number ID)',
  IG_ACCESS_TOKEN: 'Token de acceso',
  IG_ACCOUNT_ID: 'ID de la cuenta de Instagram',
  META_VERIFY_TOKEN: 'Verify token',
  META_APP_SECRET: 'App Secret',
};

function _escapar(texto) {
  const div = document.createElement('div');
  div.textContent = texto == null ? '' : String(texto);
  return div.innerHTML;
}

function _estadoCanal(panel, texto, clase = 'text-muted') {
  const p = document.querySelector(`#${panel} .canal-estado`);
  p.className = `small mt-3 mb-0 canal-estado ${clase}`;
  p.innerHTML = texto;
}

async function cargarCanales(panel) {
  const contenedor = document.querySelector(`#${panel} .canal-campos`);
  const claves = contenedor.dataset.claves.split(',');
  contenedor.innerHTML = '<p class="text-muted small">Cargando...</p>';
  _estadoCanal(panel, '');
  let datos;
  try {
    datos = await _fetchConClave('/config/canales');
  } catch (e) {
    contenedor.innerHTML = '';
    _estadoCanal(panel, 'Error cargando: ' + _escapar(e.message), 'text-danger');
    return;
  }
  contenedor.innerHTML = claves.map(clave => {
    const d = datos[clave] || {};
    const origen = !d.configurado
      ? '<span class="badge badge-danger">sin configurar</span>'
      : d.origen === 'panel'
        ? '<span class="badge badge-primary">cargado en el panel</span>'
        : '<span class="badge badge-secondary">variable de Railway</span>';
    const actual = d.configurado ? `<code>${_escapar(d.valor)}</code>` : '';
    const restaurar = d.origen === 'panel'
      ? `<a href="#" class="small ml-2" onclick="restaurarCanal('${panel}', '${clave}'); return false;">Volver a Railway</a>`
      : '';
    return `
      <div class="form-group">
        <label class="mb-1" for="canal-${clave}"><b>${_CANAL_ETIQUETAS[clave] || clave}</b></label>
        <div class="small mb-1">${origen} ${actual} ${restaurar}</div>
        <input type="${d.secreta ? 'password' : 'text'}" id="canal-${clave}" data-clave="${clave}"
               class="form-control" autocomplete="off"
               placeholder="${d.configurado ? 'Dejar vacío para no cambiarlo' : 'Pegá el valor acá'}">
      </div>`;
  }).join('');
}

async function guardarCanal(panel) {
  const valores = {};
  document.querySelectorAll(`#${panel} .canal-campos input`).forEach(input => {
    if (input.value.trim()) valores[input.dataset.clave] = input.value.trim();
  });
  if (!Object.keys(valores).length) {
    _estadoCanal(panel, 'No hay cambios para guardar.');
    return;
  }
  _estadoCanal(panel, 'Guardando...');
  try {
    await _postConfig('/config/canales', { valores });
    await cargarCanales(panel);
    _estadoCanal(panel, 'Guardado ✓ — ya está en uso.', 'text-success');
  } catch (e) {
    _estadoCanal(panel, 'Error: ' + _escapar(e.message), 'text-danger');
  }
}

async function restaurarCanal(panel, clave) {
  if (!confirm(`¿Borrar el valor cargado en el panel para "${_CANAL_ETIQUETAS[clave]}" y volver a usar la variable de Railway?`)) return;
  try {
    await _postConfig('/config/canales', { restaurar: [clave] });
    await cargarCanales(panel);
    _estadoCanal(panel, 'Listo — se usa la variable de Railway.', 'text-success');
  } catch (e) {
    _estadoCanal(panel, 'Error: ' + _escapar(e.message), 'text-danger');
  }
}

async function probarCanal(canal) {
  const panel = 'panel-' + canal;
  _estadoCanal(panel, 'Consultando a Meta...');
  try {
    const r = (await _postConfig('/config/canales/probar', {}))[canal];
    if (!r.ok) {
      _estadoCanal(panel, '✗ ' + _escapar(r.detalle), 'text-danger');
      return;
    }
    let texto = '✓ Conectado: ' + _escapar(r.detalle);
    if (r.calidad) texto += ` · calidad ${_escapar(r.calidad)}`;
    if (r.webhook) {
      const esperado = location.origin + '/webhook/whatsapp';
      texto += r.webhook === esperado
        ? '<br>✓ El webhook del número apunta a este bot.'
        : `<br><span class="text-warning">⚠ El webhook del número apunta a otro lado: ${_escapar(r.webhook)}</span>`;
    }
    _estadoCanal(panel, texto, 'text-success');
  } catch (e) {
    _estadoCanal(panel, 'Error: ' + _escapar(e.message), 'text-danger');
  }
}

// ── WEBHOOKS ───────────────────────────────────────────────────────────────────
function pintarUrlsWebhooks() {
  document.querySelectorAll('#panel-webhooks .wh-url').forEach(td => {
    td.textContent = location.origin + td.dataset.path;
  });
}

function _mostrarResultadoWebhooks(texto) {
  const pre = document.getElementById('webhooks-resultado');
  pre.style.display = 'block';
  pre.textContent = texto;
}

async function sincronizarClientes() {
  _mostrarResultadoWebhooks('Sincronizando clientes...');
  try {
    const res = await fetch('/sync-clientes');
    const d = await res.json();
    _mostrarResultadoWebhooks(`Clientes sincronizados: ${d.clientes_sincronizados}`);
  } catch (e) {
    _mostrarResultadoWebhooks('Error: ' + e.message);
  }
}

async function sincronizarTareas() {
  _mostrarResultadoWebhooks('Sincronizando tareas...');
  try {
    const res = await fetch('/sync-tareas');
    const d = await res.json();
    _mostrarResultadoWebhooks(`Tareas sincronizadas: ${d.tareas_sincronizadas}`);
  } catch (e) {
    _mostrarResultadoWebhooks('Error: ' + e.message);
  }
}

async function actualizarPreciosManual() {
  _mostrarResultadoWebhooks('Actualizando precios...');
  try {
    const res = await fetch('/actualizar-precios');
    const d = await res.json();
    _mostrarResultadoWebhooks(JSON.stringify(d, null, 2));
  } catch (e) {
    _mostrarResultadoWebhooks('Error: ' + e.message);
  }
}

async function verPlantillasWA() {
  let key = localStorage.getItem('bridgebot_api_key');
  if (!key) key = _pedirApiKey();
  if (!key) return;
  _mostrarResultadoWebhooks('Consultando plantillas...');
  try {
    const res = await fetch(`/whatsapp/plantillas?key=${encodeURIComponent(key)}`);
    const d = await res.json();
    if (res.status === 401) {
      localStorage.removeItem('bridgebot_api_key');
      _mostrarResultadoWebhooks('API key inválida — probá de nuevo.');
      return;
    }
    _mostrarResultadoWebhooks(JSON.stringify(d, null, 2));
  } catch (e) {
    _mostrarResultadoWebhooks('Error: ' + e.message);
  }
}

// ── CLIENTES ODOO ─────────────────────────────────────────────────────
let _clientesOffset = 0;
const _CLIENTES_LIMITE = 50;
let _clientesDebounce = null;

function buscarClientesOdoo() {
  clearTimeout(_clientesDebounce);
  _clientesDebounce = setTimeout(() => cargarClientesOdoo(true), 300);
}

async function cargarClientesOdoo(reset) {
  const estado = document.getElementById('estado-clientes');
  const btnMas = document.getElementById('btn-cargar-mas-clientes');
  if (reset) {
    _clientesOffset = 0;
    document.getElementById('tabla-clientes').innerHTML = '';
  }
  const q = document.getElementById('filtro-clientes').value.trim();
  estado.textContent = 'Cargando...';
  try {
    const res = await fetch(`/clientes-odoo?q=${encodeURIComponent(q)}&limite=${_CLIENTES_LIMITE}&offset=${_clientesOffset}`);
    const data = await res.json();
    document.getElementById('clientes-total').textContent = `${data.total} cliente(s) sincronizado(s)`;
    if (reset && !data.clientes.length) {
      document.getElementById('tabla-clientes').innerHTML = '<tr><td colspan="4" class="text-center text-muted">Sin resultados.</td></tr>';
      estado.textContent = '';
      btnMas.style.display = 'none';
      return;
    }
    const filas = data.clientes.map(c => `
      <tr>
        <td>${escHtml(c.nombre || '—')}</td>
        <td>${escHtml(c.telefono || '—')}</td>
        <td>${escHtml(c.email || '—')}</td>
        <td>${(c.synced_at || '').substring(0, 16).replace('T', ' ')}</td>
      </tr>`).join('');
    document.getElementById('tabla-clientes').insertAdjacentHTML('beforeend', filas);
    _clientesOffset += data.clientes.length;
    estado.textContent = '';
    btnMas.style.display = data.clientes.length === _CLIENTES_LIMITE ? 'block' : 'none';
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
}

// ── DUPLICADOS DE TELÉFONO ───────────────────────────────────────────────────
async function cargarDuplicados() {
  const alerta = document.getElementById('alerta-duplicados');
  const estado = document.getElementById('estado-duplicados');
  const lista = document.getElementById('lista-duplicados');
  lista.innerHTML = '';
  lista.classList.add('d-none');
  try {
    const res = await fetch('/clientes/duplicados');
    const grupos = await res.json();
    if (!grupos.length) {
      alerta.style.display = 'none';
      return;
    }
    alerta.style.display = 'block';
    estado.textContent = `⚠ ${grupos.length} posible(s) chat(s) duplicado(s)`;
    lista.innerHTML = grupos.map(renderGrupoDuplicado).join('');
  } catch (e) {
    alerta.style.display = 'none';
  }
}

function renderGrupoDuplicado(grupo) {
  const [primario, ...duplicados] = grupo;
  const fila = (r, esPrimario) => `
    <div class="dup-item ${esPrimario ? 'dup-primario' : ''}">
      <span class="dup-tel">${escHtml(r.ig_user_id)}</span>
      <span class="dup-nombre">${escHtml(r.nombre || '—')}</span>
      <span class="dup-meta">${r.mensajes} mensaje(s) · último: ${(r.ultimo_mensaje || '—').substring(0, 16).replace('T', ' ')}</span>
      ${esPrimario ? '<span class="badge badge-primary">Se mantiene</span>' : ''}
    </div>`;
  return `
    <div class="dup-grupo" id="dup-grupo-${primario.ig_user_id}">
      ${fila(primario, true)}
      ${duplicados.map(d => fila(d, false)).join('')}
      <button class="btn btn-primary btn-sm mt-2" onclick='unificarGrupo(${JSON.stringify(primario.ig_user_id)}, ${JSON.stringify(duplicados.map(d => d.ig_user_id))})'>Unificar</button>
      <span class="text-muted small ml-2" id="estado-dup-${primario.ig_user_id}"></span>
    </div>`;
}

async function unificarGrupo(primario, duplicados) {
  const estadoEl = document.getElementById(`estado-dup-${primario}`);
  estadoEl.textContent = 'Unificando...';
  try {
    for (const dup of duplicados) {
      await _postConfig('/clientes/unificar', { primario, duplicado: dup });
    }
    const grupoEl = document.getElementById(`dup-grupo-${primario}`);
    if (grupoEl) grupoEl.remove();
    if (!document.getElementById('lista-duplicados').children.length) {
      document.getElementById('alerta-duplicados').style.display = 'none';
    }
    cargarHistorialReciente(true);
  } catch (e) {
    estadoEl.textContent = 'Error: ' + e.message;
  }
}

// ── DERIVADOS ────────────────────────────────────────────────────────────────
const _ESTADO_DERIVACION = { pendiente: 'Pendiente', en_atencion: 'En atención', resuelta: 'Resuelta' };
const _CLAVE_OPERADOR = 'bridgebot_operador';

function _leerOperador() {
  try { return localStorage.getItem(_CLAVE_OPERADOR) || ''; } catch (e) { return ''; }
}
function guardarOperador() {
  const nombre = document.getElementById('operador-nombre').value.trim();
  try { localStorage.setItem(_CLAVE_OPERADOR, nombre); } catch (e) { /* sin storage: se escribe cada vez */ }
}
function _operadorActual() {
  const input = document.getElementById('operador-nombre');
  const nombre = input.value.trim();
  if (!nombre) {
    document.getElementById('estado-derivados').textContent = 'Escribí tu nombre arriba para tomar o resolver un chat.';
    input.focus();
  }
  return nombre;
}

function _tiempoDesde(iso) {
  if (!iso) return '';
  const min = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (min < 60) return `hace ${min} min`;
  const h = Math.round(min / 60);
  if (h < 48) return `hace ${h} h`;
  return `hace ${Math.round(h / 24)} días`;
}

function renderDerivacion(d) {
  const nombre = d.nombre || d.telefono || d.ig_user_id;
  const userIdJs = JSON.stringify(d.ig_user_id).replace(/"/g, '&quot;');
  let acciones = `<button class="btn btn-primary btn-sm" onclick="abrirChatDerivado(${userIdJs})">Abrir chat</button>`;
  if (d.estado === 'pendiente') {
    acciones += `<button class="btn btn-warning btn-sm" onclick="tomarDerivacion(${d.id})">Tomar</button>`;
  }
  if (d.estado !== 'resuelta') {
    acciones += `<button class="btn btn-success btn-sm" onclick="resolverDerivacion(${d.id}, true)">Resolver y devolver al bot</button>`;
    acciones += `<button class="btn btn-outline-secondary btn-sm" onclick="resolverDerivacion(${d.id}, false)">Resolver sin devolver</button>`;
  }
  const atiende = d.tomado_por ? `Atiende: ${escHtml(d.tomado_por)} · ` : '';
  return `
    <div class="deriv-item ${escHtml(d.estado)}" id="deriv-${d.id}">
      <div class="deriv-head">
        <span class="deriv-nombre">${escHtml(nombre)}</span>
        ${canalBadge(d.canal)}
        <span class="badge badge-light">${escHtml(d.motivo_texto || d.motivo)}</span>
        <span class="badge badge-secondary">${escHtml(_ESTADO_DERIVACION[d.estado] || d.estado)}</span>
        <span class="deriv-meta">${atiende}${_tiempoDesde(d.creado_en)}</span>
      </div>
      <div class="deriv-resumen">${escHtml(d.resumen || 'Sin resumen todavía.')}</div>
      <div class="deriv-acciones">${acciones}</div>
    </div>`;
}

async function cargarDerivados() {
  const estado = document.getElementById('estado-derivados');
  const lista = document.getElementById('lista-derivados');
  const filtro = document.getElementById('filtro-derivados').value;
  estado.textContent = 'Cargando...';
  try {
    const res = await fetch(`/derivaciones?estado=${encodeURIComponent(filtro)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lista.innerHTML = data.derivaciones.length
      ? data.derivaciones.map(renderDerivacion).join('')
      : '<p class="text-center text-muted">No hay chats derivados.</p>';
    estado.textContent = '';
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
  actualizarBadgeDerivados();
}

async function actualizarBadgeDerivados() {
  try {
    const res = await fetch('/derivaciones/pendientes');
    if (!res.ok) return;
    const { pendientes } = await res.json();
    const badge = document.getElementById('badge-derivados');
    badge.textContent = pendientes;
    badge.style.display = pendientes ? 'inline-block' : 'none';
  } catch (e) { /* el contador es informativo: se reintenta en el próximo ciclo */ }
}

async function _postDerivacion(url, body) {
  const res = await fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!res.ok) {
    const d = await res.json().catch(() => ({}));
    throw new Error(d.detail || `HTTP ${res.status}`);
  }
}

async function tomarDerivacion(id) {
  const operador = _operadorActual();
  if (!operador) return;
  try {
    await _postDerivacion(`/derivaciones/${id}/tomar`, { operador });
    cargarDerivados();
  } catch (e) {
    document.getElementById('estado-derivados').textContent = 'Error: ' + e.message;
  }
}

async function resolverDerivacion(id, devolverAlBot) {
  const operador = _operadorActual();
  if (!operador) return;
  try {
    await _postDerivacion(`/derivaciones/${id}/resolver`, { operador, devolver_al_bot: devolverAlBot });
    cargarDerivados();
  } catch (e) {
    document.getElementById('estado-derivados').textContent = 'Error: ' + e.message;
  }
}

function abrirChatDerivado(userId) {
  switchTab('historial');
  cargarConversacionDirecta(userId);
}

// ── MENSAJES EN VIVO (como una bandeja de email) ─────────────────────────────
// Cada pocos segundos se consulta la lista de conversaciones: las que tienen
// mensajes nuevos suben arriba y quedan en negrita hasta que se abren, el
// título de la pestaña muestra cuántas hay sin leer, y si la conversación
// abierta recibió algo se agregan los mensajes sin borrar lo que se está
// escribiendo. Lo leído se guarda en este navegador (localStorage).
const _LEIDOS_KEY = 'bridgebot_leidos';
const _POLL_VISIBLE_MS = 5000;
const _POLL_OCULTO_MS = 30000;
let _leidos = null;            // user_id -> fecha del último mensaje visto
let _ultimoPorUsuario = {};    // user_id -> fecha del último mensaje según la lista
let _pollEnCurso = false;
let _tituloBase = null;

function _cargarLeidos() {
  if (_leidos) return;
  try { _leidos = JSON.parse(localStorage.getItem(_LEIDOS_KEY)); } catch (e) { _leidos = null; }
}
function _guardarLeidos() {
  try { localStorage.setItem(_LEIDOS_KEY, JSON.stringify(_leidos)); } catch (e) { /* sin almacenamiento: solo dura la sesión */ }
}
function esNoLeido(r) {
  _cargarLeidos();
  if (!_leidos || r.ultimo_rol !== 'user') return false;
  return (r.ultimo_mensaje || '') > (_leidos[r.ig_user_id] || '');
}
function marcarLeido(userId, historial) {
  _cargarLeidos();
  if (!_leidos) _leidos = {};
  const ultimo = (historial && historial.length && historial[historial.length - 1].creado_en)
    || _ultimoPorUsuario[userId] || '';
  if (ultimo > (_leidos[userId] || '')) { _leidos[userId] = ultimo; _guardarLeidos(); }
  const card = document.querySelector(`.resultado-card[data-user="${CSS.escape(userId)}"]`);
  if (card) card.classList.remove('no-leido');
  _actualizarContadorNoLeidos();
}
function _actualizarContadorNoLeidos(lista) {
  const n = lista ? lista.filter(esNoLeido).length
                  : document.querySelectorAll('#recientes-grid .resultado-card.no-leido').length;
  if (_tituloBase === null || !document.title.startsWith('(')) _tituloBase = document.title.replace(/^\(\d+\) /, '');
  document.title = n ? `(${n}) ${_tituloBase}` : _tituloBase;
  const badge = document.getElementById('badge-conversaciones');
  if (badge) { badge.textContent = n; badge.style.display = n ? 'inline-block' : 'none'; }
}

async function _refrescarConversacionAbierta() {
  const box = document.getElementById('conv-box');
  if (!_currentUserId || !box) return;
  const userId = _currentUserId;
  const res = await fetch(`/conversacion/${encodeURIComponent(userId)}`);
  if (!res.ok || userId !== _currentUserId) return;
  const d = await res.json();
  const cerca = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  box.innerHTML = renderConversacion(d.historial);
  if (cerca) box.scrollTop = box.scrollHeight;
  if (document.visibilityState === 'visible') marcarLeido(userId, d.historial);
}

async function revisarMensajesNuevos() {
  if (_pollEnCurso) return;
  _pollEnCurso = true;
  try {
    _cargarLeidos();
    const limite = Math.max(_RECIENTES_LIMITE, _recientesOffset);
    const res = await fetch(`/historial-reciente?limite=${limite}&offset=0&canal=${_canalFiltro}`);
    if (!res.ok) return;
    const data = await res.json();
    if (!_leidos) {
      // Primera vez en este navegador: lo que ya existía cuenta como leído.
      _leidos = {};
      data.forEach(r => { _leidos[r.ig_user_id] = r.ultimo_mensaje || ''; });
      _guardarLeidos();
    }
    const abiertaCambio = _currentUserId && _ultimoPorUsuario[_currentUserId] !== undefined
      && data.some(r => r.ig_user_id === _currentUserId && (r.ultimo_mensaje || '') !== _ultimoPorUsuario[_currentUserId]);
    const huboCambios = data.some(r => (r.ultimo_mensaje || '') !== (_ultimoPorUsuario[r.ig_user_id] || ''));
    data.forEach(r => { _ultimoPorUsuario[r.ig_user_id] = r.ultimo_mensaje || ''; });

    const grid = document.getElementById('recientes-grid');
    if (grid && huboCambios) {
      grid.innerHTML = data.map(renderResultadoCard).join('');
      _recientesOffset = data.length;
    }
    if (abiertaCambio) await _refrescarConversacionAbierta();
    _actualizarContadorNoLeidos(data);
  } catch (e) {
    /* sin conexión o servidor reiniciando: se reintenta en el próximo ciclo */
  } finally {
    _pollEnCurso = false;
  }
}

function _programarRevision() {
  const espera = document.visibilityState === 'visible' ? _POLL_VISIBLE_MS : _POLL_OCULTO_MS;
  setTimeout(async () => { await revisarMensajesNuevos(); _programarRevision(); }, espera);
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    revisarMensajesNuevos();
    if (_currentUserId && document.getElementById('conv-box')) marcarLeido(_currentUserId);
  }
});

// ── INIT ──────────────────────────────────────────────────────────────────────
cargarBranding();
document.getElementById('desde').value = haceDias(30);
document.getElementById('hasta').value = hoy();
cargarAnalytics();
document.getElementById('operador-nombre').value = _leerOperador();
actualizarBadgeDerivados();
setInterval(actualizarBadgeDerivados, 60000);
revisarMensajesNuevos();
_programarRevision();
