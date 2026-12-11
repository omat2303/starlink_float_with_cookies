const DEFAULT_PANEL_URL = 'http://localhost:3000';

const panelInput = document.getElementById('panelUrl');
const tokenInput = document.getElementById('token');
const msg = document.getElementById('msg');

chrome.storage.local.get(['panelUrl', 'ingestToken']).then(({ panelUrl, ingestToken }) => {
  panelInput.value = panelUrl || DEFAULT_PANEL_URL;
  tokenInput.value = ingestToken || '';
});

function say(text, ok) {
  msg.textContent = text;
  msg.style.color = ok ? '#16a34a' : '#dc2626';
}

document.getElementById('save').onclick = async () => {
  let origin;
  try {
    const url = new URL(panelInput.value.trim());
    if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new Error('protocolo');
    origin = url.origin; // descarta ruta y barra final: la extensión agrega /api/auth/login
  } catch {
    say('La URL del panel no es válida. Ejemplo: http://localhost:3000', false);
    return;
  }

  // Sin permiso de host para ese origen, Chrome bloquea el fetch del service worker.
  // Se pide primero, sin awaits antes: hace falta el gesto del usuario (este clic).
  const granted = await chrome.permissions.request({ origins: [`${origin}/*`] });
  if (!granted) {
    say('Chrome no concedió permiso para ese origen: sin él no se puede enviar la cookie.', false);
    return;
  }

  await chrome.storage.local.set({ panelUrl: origin, ingestToken: tokenInput.value.trim() });
  say(`Guardado. La cookie se enviará a ${origin}/api/auth/login`, true);
};
