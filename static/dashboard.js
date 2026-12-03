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
// Fecha local (AAAA-MM-DD) — toISOString() da la fecha UTC, que en Argentina
// después de las 21 hs ya es el día siguiente.
function _fechaLocal(d) { return d.toLocaleDateString('sv-SE'); }
function hoy() { return _fechaLocal(new Date()); }
function haceDias(n) {
  const d = new Date(); d.setDate(d.getDate() - n);
  return _fechaLocal(d);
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
    </div>`;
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
const _TAB_TITULOS = { pedidos: 'Pedidos', productos: 'Productos y stock', analytics: 'Analytics', historial: 'Conversaciones', archivos: 'Archivos', config: 'Configuración', webhooks: 'Webhooks', clientes: 'Clientes' };

function switchTab(tab) {
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('#accordionSidebar .nav-item').forEach(li => li.classList.remove('active'));
  document.getElementById('panel-' + tab).classList.add('active');
  document.getElementById('navitem-' + tab).classList.add('active');
  document.getElementById('page-heading').textContent = _TAB_TITULOS[tab] || '';
  document.getElementById('filtro-analytics').style.display = tab === 'analytics' ? 'flex' : 'none';
  if (tab === 'archivos') cargarArchivos();
  if (tab === 'historial') { cargarHistorialReciente(true); cargarDuplicados(); }
  if (tab === 'config') cargarConfiguracionTab();
  if (tab === 'webhooks') pintarUrlsWebhooks();
  if (tab === 'clientes') cargarClientesOdoo(true);
  if (tab === 'pedidos') { cargarPedidos(); cargarResumenPedidos(); }
  if (tab === 'productos') { cargarProductos(); cargarSabores(); cargarMovimientos(); }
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
  estado.textContent = 'Buscando...';
  document.getElementById('resultado-historial').innerHTML = '';
  document.getElementById('lista-recientes').innerHTML = '';
  document.getElementById('btn-cargar-mas').style.display = 'none';
  try {
    const res = await fetch(`/buscar?telefono=${encodeURIComponent(tel)}`);
    const d = await res.json();
    if (!d.encontrado) {
      estado.textContent = `No se encontró ningún usuario con el teléfono "${tel}".`;
      return;
    }
    estado.textContent = '';
    mostrarConversacion(d);
  } catch (e) {
    estado.textContent = 'Error: ' + e.message;
  }
}

function renderResultadoCard(r) {
  const preview = renderContenidoMensaje(r.ultimo_texto || '').replace(/<[^>]+>/g, '').trim();
  const check = r.ultimo_rol === 'assistant' ? '<span class="check-sent">✓</span> ' : '';
  return `
    <div class="resultado-card" onclick='cargarConversacionDirecta(${JSON.stringify(r.ig_user_id)})'>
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
    if (d.zona_horaria) _zonaHoraria = d.zona_horaria;
    if (d.pedidos) activarModoPedidos();
  } catch (e) { /* mantiene los valores por defecto */ }
}

// ── CONFIGURACIÓN ─────────────────────────────────────────────────────────────
let _knowledgeCache = {};

function _pedirApiKey() {
  const key = prompt('Ingresá la API key (BRIDGE_API_KEY) para guardar cambios de configuración:');
  if (key) localStorage.setItem('bridgebot_api_key', key);
  return key;
}

async function _postConfig(url, body) {
  let key = localStorage.getItem('bridgebot_api_key');
  if (!key) key = _pedirApiKey();
  if (!key) throw new Error('Se necesita la API key para guardar');

  const intentar = (k) => fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Api-Key': k },
    body: JSON.stringify(body),
  });

  let res = await intentar(key);
  if (res.status === 401) {
    localStorage.removeItem('bridgebot_api_key');
    key = _pedirApiKey();
    if (!key) throw new Error('Se necesita la API key para guardar');
    res = await intentar(key);
  }
  if (!res.ok) {
    let detalle = `HTTP ${res.status}`;
    try { detalle = (await res.json()).detail || detalle; } catch (e) { /* sin cuerpo JSON */ }
    throw new Error(detalle);
  }
  return res.json();
}

async function cargarConfiguracionTab() {
  const estadoVars = document.getElementById('estado-config-vars');
  estadoVars.textContent = '';
  try {
    const res = await fetch('/config');
    const d = await res.json();
    document.getElementById('cfg-nombre-negocio').value = d.NOMBRE_NEGOCIO || '';
    document.getElementById('cfg-bot-nombre').value = d.BOT_NOMBRE || '';
    document.getElementById('cfg-saludo').value = d.SALUDO_BIENVENIDA || '';
    document.getElementById('cfg-direccion').value = d.DIRECCION_NEGOCIO || '';
    document.getElementById('cfg-alias').value = d.ALIAS_TRANSFERENCIA || '';
    document.getElementById('cfg-sucursales').value = d.SUCURSALES || '';
    document.getElementById('cfg-color').value = d.DASHBOARD_COLOR || '#4f46e5';
    document.getElementById('cfg-auto-respuesta').checked = !!d.AUTO_RESPUESTA;
    document.getElementById('cfg-derivar').checked = !!d.DERIVAR_AL_CONFIRMAR;
    document.getElementById('cfg-msg-derivacion').value = d.MSG_DERIVACION_PEDIDO || '';
  } catch (e) {
    estadoVars.textContent = 'Error cargando: ' + e.message;
  }

  const estadoKnowledge = document.getElementById('estado-config-knowledge');
  document.getElementById('cfg-knowledge-texto').value = 'Cargando...';
  try {
    const res = await fetch('/config/knowledge');
    _knowledgeCache = await res.json();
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
      BOT_NOMBRE: document.getElementById('cfg-bot-nombre').value.trim(),
      SALUDO_BIENVENIDA: document.getElementById('cfg-saludo').value.trim(),
      DIRECCION_NEGOCIO: document.getElementById('cfg-direccion').value.trim(),
      ALIAS_TRANSFERENCIA: document.getElementById('cfg-alias').value.trim(),
      SUCURSALES: document.getElementById('cfg-sucursales').value.trim(),
      DASHBOARD_COLOR: document.getElementById('cfg-color').value,
      AUTO_RESPUESTA: document.getElementById('cfg-auto-respuesta').checked,
      DERIVAR_AL_CONFIRMAR: document.getElementById('cfg-derivar').checked,
      MSG_DERIVACION_PEDIDO: document.getElementById('cfg-msg-derivacion').value.trim(),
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

// ── WEBHOOKS ───────────────────────────────────────────────────────────────────
async function pintarUrlsWebhooks() {
  // Filas de trabajo-listo por sucursal, generadas desde la configuración del negocio.
  try {
    const res = await fetch('/dashboard-config');
    if (res.ok) {
      const d = await res.json();
      document.getElementById('wh-desc-orden-confirmada').innerHTML = d.plantilla_orden_confirmada
        ? `Se confirma una orden de venta — envía la plantilla <code>${escHtml(d.plantilla_orden_confirmada)}</code>.`
        : 'Se confirma una orden de venta — texto libre (solo dentro de la ventana de 24hs).';
      document.querySelectorAll('#tabla-webhooks .wh-sucursal').forEach(tr => tr.remove());
      const ancla = document.querySelector('#tabla-webhooks tr');
      (d.sucursales || []).slice().reverse().forEach(s => {
        const envio = s.plantilla_wa ? `plantilla <code>${escHtml(s.plantilla_wa)}</code>` : 'texto libre';
        ancla.insertAdjacentHTML('afterend', `
          <tr class="wh-sucursal"><td><span class="badge badge-primary">POST</span></td>
            <td class="wh-url" data-path="/odoo/webhook/trabajo-listo-${encodeURIComponent(s.id)}"></td>
            <td>Trabajo listo para retirar en ${escHtml(s.nombre)}${s.direccion ? ` (${escHtml(s.direccion)})` : ''} — ${envio}.</td>
            <td><code>sale_order_id</code> (o la propia sale.order), <code>partner_id</code></td></tr>`);
      });
    }
  } catch (e) { /* deja la tabla estática */ }
  document.querySelectorAll('#tabla-webhooks .wh-url').forEach(td => {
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

// ── PEDIDOS (gestión de ventas sin Odoo) ─────────────────────────────────────
let _filtroPedidos = '';
let _zonaHoraria = 'America/Argentina/Buenos_Aires';
let _pedidosTimer = null;

const _ESTADO_PEDIDO = {
  nuevo:      { label: 'Nuevo',      cls: 'badge-danger' },
  confirmado: { label: 'Confirmado', cls: 'badge-primary' },
  listo:      { label: 'Listo',      cls: 'badge-warning' },
  entregado:  { label: 'Entregado',  cls: 'badge-success' },
  cancelado:  { label: 'Cancelado',  cls: 'badge-secondary' },
};

function etiquetaEstadoPedido(p) {
  if (p.estado === 'listo') return p.entrega === 'delivery' ? 'En camino' : 'Listo para retirar';
  return (_ESTADO_PEDIDO[p.estado] || { label: p.estado }).label;
}

function formatoPesos(n) {
  return '$' + Math.round(Number(n) || 0).toLocaleString('es-AR');
}

function activarModoPedidos() {
  document.getElementById('navitem-pedidos').style.display = '';
  document.getElementById('navitem-productos').style.display = '';
  actualizarBadgeStock();
  // Sin Odoo, la pestaña de clientes sincronizados no tiene datos.
  const cli = document.getElementById('navitem-clientes');
  if (cli) cli.style.display = 'none';
  document.getElementById('pedidos-desde').value = haceDias(30);
  document.getElementById('pedidos-hasta').value = hoy();
  switchTab('pedidos');
  if (!_pedidosTimer) _pedidosTimer = setInterval(() => {
    if (document.getElementById('panel-pedidos').classList.contains('active')) cargarPedidos();
    else actualizarBadgePedidos();
    actualizarBadgeStock();
  }, 30000);
}

function setFiltroPedidos(estado) {
  _filtroPedidos = estado;
  document.querySelectorAll('#filtro-estado-pedidos button').forEach(b =>
    b.classList.toggle('active', b.dataset.estado === estado));
  cargarPedidos();
}

function _pintarBadge(porEstado) {
  const n = (porEstado && porEstado.nuevo) || 0;
  const badge = document.getElementById('badge-pedidos-nuevos');
  badge.textContent = n;
  badge.style.display = n ? '' : 'none';
}

async function actualizarBadgePedidos() {
  try {
    const res = await fetch('/pedidos?estado=nuevo&limite=1');
    if (res.ok) _pintarBadge((await res.json()).por_estado);
  } catch (e) { /* silencioso */ }
}

async function cargarPedidos() {
  const estadoEl = document.getElementById('estado-pedidos');
  const filtro = _filtroPedidos === 'todos' ? '' : _filtroPedidos;
  try {
    const res = await fetch(`/pedidos?estado=${encodeURIComponent(filtro)}&limite=200`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();
    _pintarBadge(d.por_estado);
    let lista = d.pedidos;
    if (_filtroPedidos === '') lista = lista.filter(p => ['nuevo', 'confirmado', 'listo'].includes(p.estado));
    estadoEl.textContent = lista.length ? '' : 'No hay pedidos en esta vista.';
    document.getElementById('lista-pedidos').innerHTML = lista.map(renderPedido).join('');
  } catch (e) {
    estadoEl.textContent = 'Error cargando pedidos: ' + e.message;
  }
}

function _botonesPedido(p) {
  const b = (estado, texto, cls) =>
    `<button class="btn btn-sm ${cls}" onclick="cambiarEstadoPedido(${p.id}, '${estado}')">${texto}</button>`;
  const listo = p.entrega === 'delivery' ? 'Salió (en camino)' : 'Listo para retirar';
  const sig = {
    nuevo:      [b('confirmado', 'Confirmar', 'btn-primary'), b('cancelado', 'Cancelar', 'btn-outline-secondary')],
    confirmado: [b('listo', listo, 'btn-warning'), b('cancelado', 'Cancelar', 'btn-outline-secondary')],
    listo:      [b('entregado', 'Entregado', 'btn-success')],
  };
  return (sig[p.estado] || []).join(' ');
}

function renderPedido(p) {
  const est = _ESTADO_PEDIDO[p.estado] || { cls: 'badge-light' };
  const items = (p.items || []).map(it => `
      <li>${escHtml(String(it.cantidad))} × ${escHtml(it.producto)}${it.detalle ? ` <span class="text-muted">(${escHtml(it.detalle)})</span>` : ''}
        ${it.precio_unitario ? `<span class="text-muted">— ${formatoPesos(it.precio_unitario)} c/u</span>` : ''}</li>`).join('');
  let fecha = (p.creado_en || '').slice(0, 16).replace('T', ' ');
  try {
    fecha = new Date(p.creado_en).toLocaleString('es-AR', {
      timeZone: _zonaHoraria, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  } catch (e) { /* deja el ISO recortado */ }
  const entrega = p.entrega === 'delivery'
    ? `<i class="fas fa-motorcycle"></i> Delivery${p.direccion ? ': ' + escHtml(p.direccion) : ''}`
    : '<i class="fas fa-store"></i> Retira en sucursal';
  const uid = encodeURIComponent(p.ig_user_id);
  return `
    <div class="pedido-card">
      <div class="pedido-head">
        <div><strong>#${p.id}</strong> · ${escHtml(p.nombre || 'Sin nombre')} ${canalBadge(p.canal)}
          <span class="text-muted small ml-1">${escHtml(p.telefono || '')}</span></div>
        <div>${_badgeChat(p)}<span class="badge ${est.cls}">${escHtml(etiquetaEstadoPedido(p))}</span>
          <span class="text-muted small ml-2">${escHtml(fecha)}</span></div>
      </div>
      <ul class="pedido-items">${items}</ul>
      <div class="pedido-meta small">
        <span>${entrega}</span>
        ${p.forma_pago ? `<span><i class="fas fa-wallet"></i> ${escHtml(p.forma_pago)}</span>` : ''}
        ${p.notas ? `<span><i class="fas fa-sticky-note"></i> ${escHtml(p.notas)}</span>` : ''}
      </div>
      <div class="pedido-foot">
        <span class="pedido-total">${formatoPesos(p.total)}</span>
        <span class="pedido-acciones">
          <button class="btn btn-sm btn-link" onclick="verChatPedido('${uid}')">${p.chat_derivado ? 'Responder' : 'Ver chat'}</button>
          ${['nuevo', 'confirmado', 'listo'].includes(p.estado) ? (p.chat_derivado
            ? `<button class="btn btn-sm btn-outline-secondary" title="El bot vuelve a responder en este chat" onclick="cambiarBotPedido('${uid}', 'reanudar')">Devolver al bot</button>`
            : `<button class="btn btn-sm btn-outline-secondary" title="Pausar el bot y atender vos este chat" onclick="cambiarBotPedido('${uid}', 'pausar')">Derivar chat</button>`) : ''}
          ${_botonesPedido(p)}
        </span>
      </div>
    </div>`;
}

function _badgeChat(p) {
  if (!p.chat_derivado) return '';
  return p.cliente_espera
    ? '<span class="badge badge-danger mr-1" title="El cliente escribió y nadie le respondió todavía"><i class="fas fa-comment-dots"></i> Te escribió</span>'
    : '<span class="badge badge-info mr-1" title="El bot está pausado: este chat lo atiende la sucursal"><i class="fas fa-user"></i> Chat derivado</span>';
}

async function cambiarBotPedido(uid, accion) {
  const estadoEl = document.getElementById('estado-pedidos');
  try {
    const res = await fetch(`/usuario/${uid}/${accion}`, { method: 'POST' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    estadoEl.textContent = accion === 'pausar'
      ? 'Chat derivado: el bot no responde más en ese chat hasta que se reanude.'
      : 'Listo: el bot volvió a atender ese chat.';
    await cargarPedidos();
  } catch (e) {
    estadoEl.textContent = 'No se pudo cambiar el bot: ' + e.message;
  }
}

function verChatPedido(uid) {
  switchTab('historial');
  cargarConversacionDirecta(decodeURIComponent(uid));
}

async function cambiarEstadoPedido(id, estado) {
  const estadoEl = document.getElementById('estado-pedidos');
  try {
    const r = await _postConfig(`/pedidos/${id}/estado`, { estado });
    if (r.aviso === 'enviado') estadoEl.textContent = `Pedido #${id} actualizado — se le avisó al cliente.`;
    else if (r.aviso === 'fallido') estadoEl.textContent = `Pedido #${id} actualizado, pero NO se pudo avisar al cliente (puede estar fuera de la ventana de 24 hs de WhatsApp). Avisale manualmente.`;
    else estadoEl.textContent = `Pedido #${id} actualizado.`;
    if (r.bot_reanudado) estadoEl.textContent += ' El bot volvió a atender ese chat.';
    if (r.stock && r.stock.length) {
      const verbo = estado === 'cancelado' ? 'Stock repuesto' : 'Stock descontado';
      estadoEl.textContent += ` ${verbo}: ` + r.stock.map(m => `${m.nombre} (quedan ${_cant(m.stock_final)})`).join(', ') + '.';
      actualizarBadgeStock();
    }
    await cargarPedidos();
    cargarResumenPedidos();
  } catch (e) {
    estadoEl.textContent = 'Error actualizando el pedido: ' + e.message;
  }
}

async function cargarResumenPedidos() {
  const desde = document.getElementById('pedidos-desde').value;
  const hasta = document.getElementById('pedidos-hasta').value;
  try {
    const res = await fetch(`/pedidos/resumen?desde=${desde}&hasta=${hasta}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();
    document.getElementById('pv-pedidos').textContent = d.pedidos;
    document.getElementById('pv-entrega').textContent = `${d.retiro} retiro · ${d.delivery} delivery`;
    document.getElementById('pv-total').textContent = formatoPesos(d.total_vendido);
    document.getElementById('pv-ticket').textContent = formatoPesos(d.ticket_promedio);
    document.getElementById('pv-top').innerHTML = d.top_productos.length
      ? d.top_productos.slice(0, 5).map(([prod, n]) => `${escHtml(prod)}: <strong>${n}</strong>`).join('<br>')
      : '—';
  } catch (e) { /* las tarjetas quedan en — */ }
}

// ── PRODUCTOS Y STOCK ─────────────────────────────────────────────────────────
let _productos = [];

function _cant(n) {
  const v = Number(n) || 0;
  return Number.isInteger(v) ? String(v) : v.toLocaleString('es-AR');
}

function _pintarAlertasStock(alertas) {
  const sin = (alertas && alertas.sin_stock) || [];
  const bajo = (alertas && alertas.stock_bajo) || [];
  const badge = document.getElementById('badge-stock');
  const n = sin.length + bajo.length;
  badge.textContent = n;
  badge.style.display = n ? '' : 'none';
  const el = document.getElementById('alertas-stock');
  const partes = [];
  if (sin.length) partes.push(`<strong>Sin stock:</strong> ${sin.map(escHtml).join(', ')}`);
  if (bajo.length) partes.push(`<strong>Stock bajo:</strong> ${bajo.map(escHtml).join(', ')}`);
  el.innerHTML = partes.join('<br>');
  el.style.display = partes.length ? '' : 'none';
}

async function actualizarBadgeStock() {
  try {
    const res = await fetch('/productos?incluir_inactivos=false');
    if (res.ok) _pintarAlertasStock((await res.json()).alertas);
  } catch (e) { /* silencioso */ }
}

async function cargarProductos() {
  const estadoEl = document.getElementById('estado-productos');
  const inactivos = document.getElementById('ver-inactivos').checked;
  try {
    const res = await fetch(`/productos?incluir_inactivos=${inactivos}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();
    _productos = d.productos;
    _pintarAlertasStock(d.alertas);
    const categorias = [...new Set(_productos.map(p => p.categoria).filter(Boolean))];
    document.getElementById('lista-categorias').innerHTML = categorias.map(c => `<option value="${escHtml(c)}">`).join('');
    estadoEl.textContent = _productos.length ? '' : 'Todavía no hay productos. Mientras tanto el bot usa precios.md.';
    document.getElementById('tabla-productos').innerHTML = _productos.map(renderProducto).join('');
  } catch (e) {
    estadoEl.textContent = 'Error cargando productos: ' + e.message;
  }
}

function renderProducto(p) {
  let stock = '<span class="text-muted">sin control</span>';
  let ajuste = '';
  if (p.controla_stock) {
    const cls = p.stock <= 0 ? 'badge-danger' : (p.stock <= p.stock_minimo ? 'badge-warning' : 'badge-success');
    stock = `<span class="badge ${cls}">${_cant(p.stock)}</span>`;
    ajuste = `
      <div class="input-group input-group-sm stock-ajuste">
        <input type="number" step="any" class="form-control" id="ajuste-${p.id}" placeholder="cant.">
        <div class="input-group-append">
          <button class="btn btn-outline-success" title="Sumar al stock (ingreso de mercadería; negativo = baja)" onclick="ajustarStock(${p.id}, 'sumar')">+ Sumar</button>
          <button class="btn btn-outline-secondary" title="Dejar el stock en este número (recuento)" onclick="ajustarStock(${p.id}, 'fijar')">= Fijar</button>
        </div>
      </div>`;
  }
  return `
    <tr class="${p.activo ? '' : 'text-muted producto-oculto'}">
      <td><strong>${escHtml(p.nombre)}</strong>${p.activo ? '' : ' <span class="badge badge-secondary">oculto</span>'}
        ${p.descripcion ? `<div class="small text-muted">${escHtml(p.descripcion)}</div>` : ''}</td>
      <td>${escHtml(p.categoria || '')}</td>
      <td class="text-right">${formatoPesos(p.precio)}</td>
      <td>${stock}</td>
      <td>${ajuste}</td>
      <td class="text-nowrap">
        <button class="btn btn-sm btn-link" onclick="editarProducto(${p.id})">Editar</button>
        <button class="btn btn-sm btn-link text-secondary" onclick="toggleActivoProducto(${p.id}, ${!p.activo})">${p.activo ? 'Ocultar' : 'Mostrar'}</button>
      </td>
    </tr>`;
}

function toggleCamposStock() {
  const on = document.getElementById('prod-controla').checked;
  document.querySelectorAll('.campo-stock').forEach(el => el.style.visibility = on ? 'visible' : 'hidden');
  // El stock de un producto existente se mueve con "Ajustar stock", no desde acá.
  if (document.getElementById('prod-id').value) document.getElementById('campo-stock-inicial').style.visibility = 'hidden';
}

function _abrirFormProducto(p) {
  document.getElementById('prod-id').value = p ? p.id : '';
  document.getElementById('prod-nombre').value = p ? p.nombre : '';
  document.getElementById('prod-categoria').value = p ? p.categoria : '';
  document.getElementById('prod-precio').value = p ? p.precio : '';
  document.getElementById('prod-descripcion').value = p ? p.descripcion : '';
  document.getElementById('prod-controla').checked = p ? p.controla_stock : false;
  document.getElementById('prod-stock').value = 0;
  document.getElementById('prod-minimo').value = p ? p.stock_minimo : 0;
  document.getElementById('form-producto').style.display = '';
  toggleCamposStock();
  document.getElementById('prod-nombre').focus();
}

function nuevoProducto() { _abrirFormProducto(null); }
function editarProducto(id) { _abrirFormProducto(_productos.find(p => p.id === id)); }
function cerrarFormProducto() { document.getElementById('form-producto').style.display = 'none'; }

async function guardarProducto() {
  const estadoEl = document.getElementById('estado-productos');
  const id = document.getElementById('prod-id').value;
  const body = {
    nombre: document.getElementById('prod-nombre').value.trim(),
    categoria: document.getElementById('prod-categoria').value.trim(),
    precio: document.getElementById('prod-precio').value || 0,
    descripcion: document.getElementById('prod-descripcion').value.trim(),
    controla_stock: document.getElementById('prod-controla').checked,
    stock_minimo: document.getElementById('prod-minimo').value || 0,
  };
  if (!body.nombre) { estadoEl.textContent = 'El nombre es obligatorio.'; return; }
  if (!id) body.stock = document.getElementById('prod-stock').value || 0;
  try {
    await _postConfig(id ? `/productos/${id}` : '/productos', body);
    cerrarFormProducto();
    estadoEl.textContent = `Producto "${body.nombre}" guardado.`;
    await cargarProductos();
    cargarMovimientos();
  } catch (e) {
    estadoEl.textContent = 'Error guardando el producto: ' + e.message;
  }
}

async function toggleActivoProducto(id, activo) {
  try {
    await _postConfig(`/productos/${id}`, { activo });
    await cargarProductos();
  } catch (e) {
    document.getElementById('estado-productos').textContent = 'Error: ' + e.message;
  }
}

async function ajustarStock(id, modo) {
  const estadoEl = document.getElementById('estado-productos');
  const input = document.getElementById(`ajuste-${id}`);
  if (input.value === '') { estadoEl.textContent = 'Ingresá una cantidad.'; return; }
  try {
    const r = await _postConfig(`/productos/${id}/stock`, { modo, cantidad: input.value });
    const p = _productos.find(x => x.id === id);
    estadoEl.textContent = `${p ? p.nombre : 'Producto'}: stock ahora ${_cant(r.stock)}.`;
    await cargarProductos();
    cargarMovimientos();
  } catch (e) {
    estadoEl.textContent = 'Error ajustando stock: ' + e.message;
  }
}

// ── IMPORTAR / EXPORTAR PRODUCTOS ────────────────────────────────────────────
let _importacion = null;  // { archivo, contenido (base64) }

function abrirImportacion() {
  document.getElementById('panel-importar').style.display = '';
  cerrarFormProducto();
}

function cerrarImportacion() {
  document.getElementById('panel-importar').style.display = 'none';
  document.getElementById('imp-archivo').value = '';
  document.getElementById('imp-preview').innerHTML = '';
  document.getElementById('imp-estado').textContent = '';
  document.getElementById('imp-aplicar').disabled = true;
  _importacion = null;
}

function _leerBase64(file) {
  return new Promise((resolve, reject) => {
    const lector = new FileReader();
    lector.onload = () => resolve(String(lector.result).split(',', 2)[1] || '');
    lector.onerror = () => reject(new Error('No se pudo leer el archivo'));
    lector.readAsDataURL(file);
  });
}

const _ACCION_IMP = {
  crear:       { label: 'Nuevo',       cls: 'badge-success' },
  actualizar:  { label: 'Actualiza',   cls: 'badge-primary' },
  sin_cambios: { label: 'Sin cambios', cls: 'badge-light' },
  error:       { label: 'Error',       cls: 'badge-danger' },
};

function _pintarImportacion(r, aplicada) {
  const s = r.resumen;
  document.getElementById('imp-estado').innerHTML = (aplicada ? '<strong>Importación aplicada:</strong> ' : '<strong>Vista previa:</strong> ')
    + `${s.crear} nuevos · ${s.actualizar} actualizados · ${s.sin_cambios} sin cambios`
    + (s.error ? ` · <span class="text-danger">${s.error} con error (se saltean)</span>` : '');
  document.getElementById('imp-preview').innerHTML = `
    <table class="table table-sm small mb-0">
      <thead><tr><th>Fila</th><th>Producto</th><th></th><th>Cambios</th></tr></thead>
      <tbody>${r.filas.map(f => {
        const a = _ACCION_IMP[f.accion] || { label: f.accion, cls: 'badge-light' };
        return `<tr><td>${f.fila}</td><td>${escHtml(f.nombre || '—')}</td>
          <td><span class="badge ${a.cls}">${a.label}</span></td>
          <td>${f.error ? `<span class="text-danger">${escHtml(f.error)}</span>` : escHtml((f.cambios || []).join(' · '))}</td></tr>`;
      }).join('')}</tbody>
    </table>`;
  document.getElementById('imp-aplicar').disabled = aplicada || !(s.crear + s.actualizar);
}

async function previsualizarImportacion() {
  const input = document.getElementById('imp-archivo');
  const estado = document.getElementById('imp-estado');
  document.getElementById('imp-aplicar').disabled = true;
  document.getElementById('imp-preview').innerHTML = '';
  if (!input.files.length) return;
  const file = input.files[0];
  if (file.size > 5 * 1024 * 1024) { estado.textContent = 'El archivo supera los 5 MB.'; return; }
  estado.textContent = 'Leyendo archivo...';
  try {
    _importacion = { archivo: file.name, contenido: await _leerBase64(file) };
    const r = await _postConfig('/productos/importar', {
      ..._importacion, modo_stock: document.getElementById('imp-modo').value, aplicar: false });
    _pintarImportacion(r, false);
  } catch (e) {
    estado.textContent = 'No se pudo leer: ' + e.message;
  }
}

async function aplicarImportacion() {
  if (!_importacion) return;
  const estado = document.getElementById('imp-estado');
  const boton = document.getElementById('imp-aplicar');
  boton.disabled = true;
  estado.textContent = 'Aplicando...';
  try {
    const r = await _postConfig('/productos/importar', {
      ..._importacion, modo_stock: document.getElementById('imp-modo').value, aplicar: true });
    _pintarImportacion(r, true);
    _importacion = null;
    document.getElementById('imp-archivo').value = '';
    await cargarProductos();
    cargarMovimientos();
  } catch (e) {
    estado.textContent = 'Error aplicando la importación: ' + e.message;
    boton.disabled = false;
  }
}

const _MOTIVO_STOCK = { ingreso: 'Ingreso', ajuste: 'Ajuste', venta: 'Venta', devolucion: 'Devolución' };

async function cargarMovimientos() {
  try {
    const res = await fetch('/stock/movimientos?limite=50');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const movs = await res.json();
    document.getElementById('tabla-movimientos').innerHTML = movs.length ? movs.map(m => {
      let fecha = (m.creado_en || '').slice(0, 16).replace('T', ' ');
      try {
        fecha = new Date(m.creado_en).toLocaleString('es-AR', {
          timeZone: _zonaHoraria, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
      } catch (e) { /* deja el ISO recortado */ }
      const motivo = (_MOTIVO_STOCK[m.motivo] || m.motivo) + (m.pedido_id ? ` #${m.pedido_id}` : '');
      const cls = m.cantidad < 0 ? 'text-danger' : 'text-success';
      return `<tr title="${escHtml(m.nota || '')}"><td>${escHtml(fecha)}</td><td>${escHtml(m.producto || '—')}</td>
        <td>${escHtml(motivo)}${m.nota ? ' <i class="fas fa-comment-dots text-muted"></i>' : ''}</td>
        <td class="text-right ${cls}">${m.cantidad > 0 ? '+' : ''}${_cant(m.cantidad)}</td>
        <td class="text-right">${_cant(m.stock_final)}</td></tr>`;
    }).join('') : '<tr><td colspan="5" class="text-muted">Sin movimientos todavía.</td></tr>';
  } catch (e) { /* queda vacío */ }
}

async function cargarSabores() {
  try {
    const res = await fetch('/sabores');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const sabores = await res.json();
    document.getElementById('lista-sabores').innerHTML = sabores.length ? sabores.map(s => `
      <span class="sabor-chip ${s.disponible ? 'disponible' : 'agotado'}" title="${s.disponible ? 'Disponible — tocá para marcar agotado' : 'Agotado — tocá para marcar disponible'}"
            onclick="toggleSabor(${s.id}, ${!s.disponible})">
        ${escHtml(s.nombre)}${s.disponible ? '' : ' (agotado)'}
        <i class="fas fa-times ml-1" title="Eliminar" onclick="event.stopPropagation(); eliminarSabor(${s.id})"></i>
      </span>`).join('') : '<span class="text-muted small">Sin sabores cargados. Si no cargás ninguno, el bot usa los del knowledge.</span>';
  } catch (e) { /* queda vacío */ }
}

async function agregarSabor() {
  const input = document.getElementById('nuevo-sabor');
  const nombre = input.value.trim();
  if (!nombre) return;
  try {
    await _postConfig('/sabores', { nombre });
    input.value = '';
    cargarSabores();
  } catch (e) { alert('No se pudo agregar el sabor: ' + e.message); }
}

async function toggleSabor(id, disponible) {
  try { await _postConfig(`/sabores/${id}`, { disponible }); cargarSabores(); }
  catch (e) { alert('No se pudo actualizar el sabor: ' + e.message); }
}

async function eliminarSabor(id) {
  if (!confirm('¿Eliminar este sabor de la lista?')) return;
  try { await _postConfig(`/sabores/${id}/eliminar`, {}); cargarSabores(); }
  catch (e) { alert('No se pudo eliminar el sabor: ' + e.message); }
}

// ── INIT ──────────────────────────────────────────────────────────────────────
cargarBranding();
document.getElementById('desde').value = haceDias(30);
document.getElementById('hasta').value = hoy();
cargarAnalytics();
