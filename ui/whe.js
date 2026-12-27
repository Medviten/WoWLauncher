// WHE: first-run setup, saved game login, and hands-off install/update. Kept apart from the Esteria
// scripts so upstream launcher changes merge cleanly.

const SYNC_RECHECK_MS = 2 * 60 * 1000;
const SYNC_RETRY_MS = 30 * 1000;
const SYNC_PERIODIC_MS = 15 * 60 * 1000;
let lastSyncAt = 0;
let lastSyncFailed = false;

// Verifies against the manifest, then installs or updates without asking.
async function syncClient() {
  if (appState.updateRunning || !appState.settings.gamePath) return;
  const result = await verifyInstallation({ silent: true });
  lastSyncAt = Date.now();
  lastSyncFailed = !result;
  if (!result) {
    // The server is out of reach, which must not stop someone playing an installed client.
    const info = await invokeTauri('launcher_diagnostics', { settings: appState.settings }).catch(() => null);
    appState.clientInstalled = Boolean(info?.wowExists);
    appState.needsRepair = false;
    updatePlayState();
    return;
  }
  if (appState.gameRunning) return;
  if (appState.needsRepair || !appState.clientInstalled) await repairInstallation();
  await installRequiredAddons({ silent: true });
  await autoUpdateManagedAddons({ silent: true });
}

async function syncIfStale() {
  if (Date.now() - lastSyncAt > SYNC_RECHECK_MS) await syncClient();
}

function startBackgroundSync() {
  loadManifestPatches();
  setInterval(() => {
    if (!appState.settings.setupComplete || appState.updateRunning || appState.gameRunning || appState.downloadPaused) return;
    const wait = lastSyncFailed ? SYNC_RETRY_MS : SYNC_PERIODIC_MS;
    if (Date.now() - lastSyncAt >= wait) {
      syncClient();
      refreshRealmStatus();
    }
  }, SYNC_RETRY_MS);
}

async function prepareSetupScreen() {
  if (appState.settings.setupComplete) return;
  const suggested = appState.settings.gamePath || await invokeTauri('default_install_path');
  $('#setupPathInput').value = suggested || '';
}

$('#setupBrowseButton').addEventListener('click', async () => {
  const folder = await invokeTauri('choose_install_directory');
  if (folder) $('#setupPathInput').value = folder;
});

async function completeSetup() {
  const error = $('#authError');
  const gamePath = $('#setupPathInput').value.trim();
  const account = $('#accountUsernameInput').value.trim();
  const password = $('#accountPasswordInput').value;
  error.hidden = true;
  if (!gamePath) {
    error.textContent = 'Choose an install folder.';
    error.hidden = false;
    return;
  }
  if (Boolean(account) !== Boolean(password)) {
    error.textContent = 'Enter both the account and the password, or leave both blank.';
    error.hidden = false;
    return;
  }
  try {
    if (account) await invokeTauri('save_game_login', { account, password });
    // A new install starts with only the required patches; the Patches page turns on the rest.
    const next = { ...appState.settings, gamePath, autoLogin: Boolean(account), setupComplete: true, enabledPatches: appState.settings.enabledPatches ?? [] };
    appState.settings = (await invokeTauri('save_settings', { settings: next })) || next;
  } catch (failure) {
    error.textContent = String(failure);
    error.hidden = false;
    return;
  }
  $('#accountPasswordInput').value = '';
  populateSettingsForm();
  refreshAccounts();
  syncAccountGate();
  updatePlayState();
  await syncClient();
}

let addingAccount = false;

async function populateLoginForm() {
  const saved = await invokeTauri('get_saved_login').catch(() => null);
  const adding = addingAccount;
  addingAccount = false;
  $('#loginAccountInput').value = adding ? '' : saved?.account || '';
  $('#loginPasswordInput').value = '';
  $('#loginPasswordInput').placeholder = !adding && saved?.hasPassword ? 'Saved. Type to replace it.' : 'Not saved';
  $('#autoLoginInput').checked = Boolean(appState.settings.autoLogin);
  if (adding) $('#loginAccountInput').focus();
}

// Called while the settings dialog saves. A blank password keeps the saved one (or switches to another
// saved account); a new account with a password is added; a blank account forgets the current one.
async function saveLoginFromSettings(nextSettings) {
  const account = $('#loginAccountInput').value.trim();
  const password = $('#loginPasswordInput').value;
  const saved = await invokeTauri('get_saved_login');
  if (!account) {
    await invokeTauri('clear_game_login');
    nextSettings.autoLogin = (saved?.accounts?.length || 0) > 1 && $('#autoLoginInput').checked;
    return;
  }
  if (password) {
    await invokeTauri('save_game_login', { account, password });
  } else if (saved?.accounts?.some((name) => name.toLowerCase() === account.toLowerCase())) {
    await invokeTauri('select_game_account', { account });
  } else {
    throw new Error('Enter the password for this account.');
  }
  nextSettings.autoLogin = $('#autoLoginInput').checked;
}

// Home's account picker: the saved accounts, plus a way to add one. Play logs in with the chosen one.
async function refreshAccounts() {
  const saved = await invokeTauri('get_saved_login').catch(() => null);
  const accounts = saved?.accounts || [];
  $('#accountPicker').hidden = accounts.length === 0;
  const select = $('#accountSelect');
  select.replaceChildren(...[...accounts, ''].map((name) => {
    const option = document.createElement('option');
    option.value = name;
    option.textContent = name || 'Add or create account…';
    return option;
  }));
  select.value = saved?.account || '';
  $('#forgetAccountButton').disabled = !saved?.account;
}

// Creates the account typed in Settings on the server, then saves it as the current one.
$('#createAccountButton').addEventListener('click', async () => {
  const button = $('#createAccountButton');
  const account = $('#loginAccountInput').value.trim();
  const password = $('#loginPasswordInput').value;
  if (!/^[A-Za-z0-9]{3,17}$/.test(account) || password.length < 6 || password.length > 16) {
    showToast('Type a name of 3-17 letters or digits and a password of 6-16 characters first.', 5200);
    return;
  }
  button.disabled = true;
  try {
    await invokeTauri('register_game_account', { settings: appState.settings, account, password });
    await invokeTauri('save_game_login', { account, password });
    $('#loginPasswordInput').value = '';
    $('#loginPasswordInput').placeholder = 'Saved. Type to replace it.';
    showToast(`Account ${account} created and saved.`);
    await refreshAccounts();
  } catch (error) {
    showToast(String(error), 6000);
  } finally {
    button.disabled = false;
  }
});

// Forgets the chosen account (a mistyped or deleted one); the next saved account takes over.
$('#forgetAccountButton').addEventListener('click', async () => {
  const account = $('#accountSelect').value;
  if (!account) return;
  try {
    await invokeTauri('select_game_account', { account });
    await invokeTauri('clear_game_login');
    const saved = await invokeTauri('get_saved_login');
    if (!saved?.accounts?.length && appState.settings.autoLogin) {
      const next = { ...appState.settings, autoLogin: false };
      appState.settings = (await invokeTauri('save_settings', { settings: next })) || next;
    }
    showToast(`Forgot ${account}.`);
  } catch (error) {
    showToast(String(error), 5200);
  }
  await refreshAccounts();
});

$('#accountSelect').addEventListener('change', async () => {
  const account = $('#accountSelect').value;
  if (!account) {
    addingAccount = true;
    await refreshAccounts();
    openSettings();
    return;
  }
  try {
    await invokeTauri('select_game_account', { account });
    showToast(appState.gameRunning ? `Account set to ${account}. It is used the next time you press Play.` : `Account set to ${account}.`);
  } catch (error) {
    showToast(String(error), 5200);
  }
  await refreshAccounts();
});

// Files too big for the launcher (manifest manualUrl): links to download them by hand.
function showManualDownloads() {
  const list = $('#manualList');
  list.replaceChildren(...appState.manualFiles.map((file) => {
    const item = document.createElement('li');
    const name = document.createElement('span');
    name.textContent = file.path.replace(/^Data[\/]/, '');
    if (file.size) {
      const size = document.createElement('span');
      size.className = 'whe-manual-size';
      size.textContent = formatBytes(file.size);
      name.append(size);
    }
    const link = document.createElement('button');
    link.className = 'dialog-secondary';
    link.type = 'button';
    link.textContent = 'Download';
    link.addEventListener('click', () => openExternal(file.url));
    item.append(name, link);
    return item;
  }));
  $('#manualBackdrop').hidden = false;
}

$('#manualCloseButton').addEventListener('click', () => { $('#manualBackdrop').hidden = true; });
$('#manualOpenDataButton').addEventListener('click', () => {
  invokeTauri('open_client_subfolder', { settings: appState.settings, folder: 'Data' })
    .catch((error) => showToast(String(error), 5200));
});
$('#manualCheckButton').addEventListener('click', async () => {
  await verifyInstallation();
  if (!appState.manualFiles.length) $('#manualBackdrop').hidden = true;
  else showManualDownloads();
});

// Patches page: the manifest's patches, off until the player turns them on (required ones always on).
// Switchable ones (the 2010 patch) stay out of "Enable every patch" and, once on, get a switch on Home.
let manifestPatches = [];
let selectedPatchId = '';
let patchBusy = false;

function patchIsOn(patch) {
  if (!patch.optional) return true;
  const enabled = appState.settings.enabledPatches;
  if (Array.isArray(enabled)) return enabled.includes(patch.id);
  return !patch.switchable && !(appState.settings.skippedPatches || []).includes(patch.id);
}

async function loadManifestPatches() {
  if (!appState.settings.manifestSource) {
    manifestPatches = [];
  } else {
    try {
      manifestPatches = (await invokeTauri('fetch_patches', { settings: appState.settings })) || [];
    } catch (error) {
      console.warn('Could not load the patch list', error);
    }
  }
  manifestPatches.sort((a, b) => Number(Boolean(b.switchable)) - Number(Boolean(a.switchable))
    || logoRank(a) - logoRank(b));
  renderPatches();
  renderPatchSwitch();
}

// The expansion that first added the patch's content (manifest "logo"); images ship with the launcher.
const PATCH_LOGOS = ['bfa', 'cata', 'classic', 'dragonflight', 'forever', 'legion', 'maelstrom', 'midnight', 'mop', 'shadowlands', 'sirus', 'turtle', 'tww', 'wod', 'worgoblin', 'wotlk'];

// Patch groups by logo: WHE, Open Azeroth, the expansions in release order, then custom worlds alphabetically.
const LOGO_ORDER = ['worgoblin', 'maelstrom', 'classic', 'wotlk', 'cata', 'mop', 'wod', 'legion', 'bfa', 'shadowlands',
  'dragonflight', 'tww', 'midnight', 'forever', 'turtle'];

function logoRank(patch) {
  const rank = LOGO_ORDER.indexOf(patch.logo);
  return rank < 0 ? LOGO_ORDER.length : rank;
}

function patchLogo(patch, className) {
  if (!PATCH_LOGOS.includes(patch.logo)) return null;
  const image = document.createElement('img');
  image.className = className;
  image.src = `logos/${patch.logo}.png`;
  image.alt = '';
  return image;
}

function renderPatches() {
  const list = $('#patchesList');
  const detail = $('#patchDetail');
  const empty = $('#patchesEmpty');
  list.replaceChildren();
  detail.replaceChildren();
  detail.hidden = true;
  empty.hidden = manifestPatches.length > 0;
  if (!manifestPatches.length) {
    empty.textContent = appState.settings.manifestSource ? 'This server lists no patches.' : 'No client manifest is set.';
    return;
  }
  const selected = manifestPatches.find((patch) => patch.id === selectedPatchId) || manifestPatches[0];
  selectedPatchId = selected.id;

  manifestPatches.forEach((patch, index) => {
    if (index > 0 && manifestPatches[index - 1].switchable && !patch.switchable) {
      const divider = document.createElement('div');
      divider.className = 'patch-divider';
      list.append(divider);
    }
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'addon-row';
    row.classList.toggle('is-selected', patch === selected);
    const title = document.createElement('strong');
    title.textContent = patch.title;
    const state = document.createElement('span');
    state.className = `addon-state${patchIsOn(patch) ? ' is-installed' : ''}`;
    state.textContent = !patch.optional ? 'Required' : patchIsOn(patch) ? 'On' : 'Off';
    row.append(title, state);
    const logo = patchLogo(patch, 'patch-logo');
    if (logo) {
      row.classList.add('has-logo');
      row.append(logo);
    }
    row.addEventListener('click', () => {
      selectedPatchId = patch.id;
      renderPatches();
    });
    list.append(row);
  });

  detail.hidden = false;
  const heading = document.createElement('h3');
  heading.textContent = selected.title;
  const meta = document.createElement('div');
  meta.className = 'addon-meta';
  meta.textContent = !selected.optional ? 'Required' : patchIsOn(selected) ? 'On' : 'Off';
  const description = document.createElement('p');
  description.textContent = selected.description || 'No description.';
  const largeLogo = patchLogo(selected, 'patch-logo-large');
  if (largeLogo) detail.append(largeLogo);
  detail.append(heading, meta, description);
  if (selected.switchable) {
    const note = document.createElement('p');
    note.textContent = 'Not part of "Enable every patch". Once it is on, a switch on Home loads it or sets it aside in Data\\tmpstore, without downloading it again.';
    detail.append(note);
  }
  const actions = document.createElement('div');
  actions.className = 'addon-actions';
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'primary';
  button.textContent = !selected.optional ? 'Required' : patchIsOn(selected) ? 'Turn off' : 'Turn on';
  button.disabled = !selected.optional || patchBusy || !appState.settings.gamePath;
  button.addEventListener('click', () => {
    const on = manifestPatches.filter((patch) => patch.optional && patchIsOn(patch)).map((patch) => patch.id);
    changeEnabledPatches(patchIsOn(selected) ? on.filter((id) => id !== selected.id) : [...on, selected.id]);
  });
  actions.append(button);
  detail.append(actions);
  $('#enableAllPatchesButton').disabled = patchBusy
    || manifestPatches.every((patch) => !patch.optional || patch.switchable || patchIsOn(patch));
}

// Saves the choice, then downloads what was turned on and removes what was turned off.
async function changeEnabledPatches(ids) {
  if (patchBusy) return;
  patchBusy = true;
  renderPatches();
  try {
    const next = { ...appState.settings, enabledPatches: ids };
    appState.settings = (await invokeTauri('save_settings', { settings: next })) || next;
    renderPatchSwitch();
    await syncClient();
  } catch (error) {
    showToast(String(error), 6000);
  } finally {
    patchBusy = false;
    renderPatches();
  }
}

// One Home switch per switchable patch that is on (the 2010 patch, the HD characters).
function renderPatchSwitch() {
  const row = $('#patchSwitches');
  row.replaceChildren(...manifestPatches.filter((entry) => entry.switchable && patchIsOn(entry)).map((patch) => {
    const label = document.createElement('label');
    label.className = 'whe-patch-switch';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = !(appState.settings.parkedPatches || []).includes(patch.id);
    box.addEventListener('change', () => switchPatch(patch.id, box));
    const title = document.createElement('span');
    title.textContent = patch.title;
    label.append(box, title);
    return label;
  }));
  $('#vulkanInput').checked = Boolean(appState.settings.vulkan);
}

async function switchPatch(id, box) {
  const previous = appState.settings;
  const parked = (previous.parkedPatches || []).filter((entry) => entry !== id);
  if (!box.checked) parked.push(id);
  box.disabled = true;
  try {
    const next = { ...previous, parkedPatches: parked };
    appState.settings = (await invokeTauri('save_settings', { settings: next })) || next;
    await invokeTauri('apply_patch_switches', { settings: appState.settings });
  } catch (error) {
    appState.settings = (await invokeTauri('save_settings', { settings: previous }).catch(() => null)) || previous;
    showToast(String(error), 6000);
  } finally {
    renderPatchSwitch();
  }
}

$('#vulkanInput').addEventListener('change', async () => {
  const next = { ...appState.settings, vulkan: $('#vulkanInput').checked };
  try {
    appState.settings = (await invokeTauri('save_settings', { settings: next })) || next;
  } catch (error) {
    showToast(String(error), 6000);
  }
  renderPatchSwitch();
});

$('#patchesNavButton').addEventListener('click', () => {
  document.body.classList.remove('mode-news', 'mode-community');
  setLauncherView('patches');
  loadManifestPatches();
});
$('#closePatchesButton').addEventListener('click', restoreMainView);
$('#enableAllPatchesButton').addEventListener('click', () => {
  const ids = manifestPatches.filter((patch) => patch.optional && (patchIsOn(patch) || !patch.switchable)).map((patch) => patch.id);
  changeEnabledPatches(ids);
});
