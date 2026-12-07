/* DXA Web 控制台：登录、资料配置、设备、场景、提醒、技能、历史与运维。 */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var state = {
    token: '', refresh: '', username: '', admin: false, tts: false,
    view: '', conversationId: '', lastAnswer: '', devices: [], profile: {},
    regions: null, regionIndex: null, cityCode: '', cityLabel: ''
  };

  /* ------------------------------------------------------------------ */
  /* 基础工具                                                            */
  /* ------------------------------------------------------------------ */

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function toast(message, isError) {
    var box = $('toast');
    box.textContent = message;
    box.className = 'toast show' + (isError ? ' err' : '');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { box.className = 'toast'; }, 2600);
  }

  function fmtTime(iso) {
    if (!iso) return '—';
    var text = String(iso).replace('T', ' ');
    return text.length > 16 ? text.slice(5, 16) : text;
  }

  function saveAuth(data) {
    state.token = data.access_token || state.token;
    state.refresh = data.refresh_token || state.refresh;
    if (data.user && data.user.username) state.username = data.user.username;
    localStorage.setItem('dxa_token', state.token);
    localStorage.setItem('dxa_refresh', state.refresh);
    localStorage.setItem('dxa_user', state.username || '');
  }

  function clearAuth() {
    state.token = ''; state.refresh = ''; state.username = ''; state.admin = false;
    ['dxa_token', 'dxa_refresh', 'dxa_user'].forEach(function (key) { localStorage.removeItem(key); });
  }

  async function refreshToken() {
    if (!state.refresh) return false;
    try {
      var res = await fetch('/api/v1/auth/refresh', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: state.refresh })
      });
      if (!res.ok) return false;
      saveAuth(await res.json());
      return true;
    } catch (err) { return false; }
  }

  async function request(path, options) {
    options = options || {};
    var method = options.method || 'GET';
    var payload = options.body ? JSON.stringify(options.body) : undefined;
    var headers = {};
    if (options.body) headers['Content-Type'] = 'application/json';
    if (state.token) headers.Authorization = 'Bearer ' + state.token;

    var res = await fetch(path, { method: method, headers: headers, body: payload });
    if (res.status === 401 && await refreshToken()) {
      headers.Authorization = 'Bearer ' + state.token;
      res = await fetch(path, { method: method, headers: headers, body: payload });
    }
    if (!res.ok) {
      var detail = '';
      try {
        var data = await res.json();
        detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || data);
      } catch (err) { /* 非 JSON 响应 */ }
      var error = new Error(detail || ('请求失败（' + res.status + '）'));
      error.status = res.status;
      throw error;
    }
    if (options.raw) return res;
    if (options.text) return res.text();
    return res.json();
  }

  async function requestBlob(path) {
    var res = await request(path, { raw: true });
    return res.blob();
  }

  /* ------------------------------------------------------------------ */
  /* 登录                                                                */
  /* ------------------------------------------------------------------ */

  var loginMode = 'login';

  function setLoginMode(mode) {
    loginMode = mode;
    Array.prototype.forEach.call(document.querySelectorAll('#loginTabs .tab'), function (tab) {
      tab.classList.toggle('active', tab.dataset.mode === mode);
    });
    $('userWrap').classList.toggle('hidden', mode === 'sms');
    $('pwdWrap').classList.toggle('hidden', mode === 'sms');
    $('confirmWrap').classList.toggle('hidden', mode !== 'register');
    $('phoneWrap').classList.toggle('hidden', mode !== 'sms');
    $('loginSubmit').textContent = mode === 'login' ? '登录' : (mode === 'register' ? '注册并登录' : '验证码登录');
    loginMessage('');
  }

  function loginMessage(text, isError) {
    var box = $('loginMsg');
    box.textContent = text || '';
    box.className = 'msg' + (isError ? ' err' : '');
  }

  function setupLogin() {
    Array.prototype.forEach.call(document.querySelectorAll('#loginTabs .tab'), function (tab) {
      tab.addEventListener('click', function () { setLoginMode(tab.dataset.mode); });
    });

    $('sendSms').addEventListener('click', async function () {
      var phone = $('phone').value.trim();
      if (!/^1[3-9]\d{9}$/.test(phone)) { loginMessage('请输入正确的 11 位手机号', true); return; }
      try {
        var data = await request('/api/v1/auth/sms/send', { method: 'POST', body: { phone: phone, purpose: 'login' } });
        loginMessage(data.dev_code ? ('开发模式验证码：' + data.dev_code) : '验证码已发送，5 分钟内有效', false);
      } catch (err) { loginMessage(err.message, true); }
    });

    $('loginForm').addEventListener('submit', async function (event) {
      event.preventDefault();
      var username = $('username').value.trim();
      var password = $('password').value;
      var confirm = $('confirmPassword').value;
      var phone = $('phone').value.trim();
      var code = $('code').value.trim();
      var path, body;

      if (loginMode === 'sms') {
        if (!phone || !code) { loginMessage('请输入手机号和验证码', true); return; }
        path = '/api/v1/auth/sms/login'; body = { phone: phone, code: code };
      } else if (loginMode === 'register') {
        if (!username || !password) { loginMessage('请输入账号和密码', true); return; }
        if (password.length < 6) { loginMessage('密码至少 6 位', true); return; }
        if (password !== confirm) { loginMessage('两次输入的密码不一致', true); return; }
        path = '/api/v1/auth/register';
        body = { username: username, password: password, confirm_password: confirm };
      } else {
        if (!username || !password) { loginMessage('请输入账号和密码', true); return; }
        path = '/api/v1/auth/login'; body = { username: username, password: password };
      }

      $('loginSubmit').disabled = true;
      loginMessage('请求中…');
      try {
        var data = await request(path, { method: 'POST', body: body });
        saveAuth(data);
        loginMessage('');
        await enterConsole();
      } catch (err) {
        loginMessage(err.message, true);
      } finally {
        $('loginSubmit').disabled = false;
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* 控制台框架                                                          */
  /* ------------------------------------------------------------------ */

  var loaders = {
    chat: function () { $('chatInput').focus(); },
    profile: loadProfile,
    settings: loadSettings,
    devices: loadDevices,
    scenes: loadScenes,
    reminders: loadReminders,
    skills: loadSkills,
    history: loadHistory,
    ops: loadOps
  };

  function setView(name) {
    state.view = name;
    Array.prototype.forEach.call(document.querySelectorAll('#nav .nav-item[data-view]'), function (item) {
      item.classList.toggle('active', item.dataset.view === name);
    });
    Array.prototype.forEach.call(document.querySelectorAll('.view'), function (view) {
      view.classList.toggle('hidden', view.id !== 'view-' + name);
    });
    if (loaders[name]) {
      Promise.resolve(loaders[name]()).catch(function (err) { toast(err.message, true); });
    }
  }

  function setupConsole() {
    Array.prototype.forEach.call(document.querySelectorAll('#nav .nav-item[data-view]'), function (item) {
      item.addEventListener('click', function () { setView(item.dataset.view); });
    });

    $('logoutBtn').addEventListener('click', async function () {
      try { await request('/api/v1/auth/logout', { method: 'POST' }); } catch (err) { /* 忽略 */ }
      clearAuth();
      showLogin();
      loginMessage('已退出登录');
    });

    $('refreshBtn').addEventListener('click', function () {
      setView(state.view || 'chat');
      toast('已刷新');
    });

    /* 对话 */
    $('chatSend').addEventListener('click', sendChat);
    $('chatInput').addEventListener('keydown', function (event) {
      if (event.key === 'Enter') { event.preventDefault(); sendChat(); }
    });
    $('newChatBtn').addEventListener('click', function () {
      state.conversationId = '';
      state.lastAnswer = '';
      $('chatLog').innerHTML = '<div class="empty">已开启新会话，输入指令开始测试。</div>';
      $('chatMeta').textContent = '新会话';
    });
    $('replayBtn').addEventListener('click', playAnswer);

    /* 资料 */
    $('profileForm').addEventListener('submit', saveProfile);
    $('pfCityBtn').addEventListener('click', openCityPicker);
    $('cityClose').addEventListener('click', closeCityPicker);
    $('cityCancel').addEventListener('click', closeCityPicker);
    $('cityConfirm').addEventListener('click', confirmCity);
    $('cityModal').addEventListener('click', function (event) {
      if (event.target === this) closeCityPicker();
    });
    $('citySearch').addEventListener('input', onCitySearch);
    $('citySearch').addEventListener('keydown', function (event) {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      var first = $('cityResults').querySelector('.search-item[data-code]');
      if (first) pickCityResult(first.dataset.code);
    });
    $('cityResults').addEventListener('click', function (event) {
      var item = event.target.closest('.search-item');
      if (item && item.dataset.code) pickCityResult(item.dataset.code);
    });
    $('cityProvince').addEventListener('change', function () { cityTouched = true; fillCities(this.value); });
    $('cityCity').addEventListener('change', function () { cityTouched = true; fillDistricts(this.value); });
    $('cityDistrict').addEventListener('change', function () { cityTouched = true; updateCityPreview(); });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && !$('cityModal').classList.contains('hidden')) closeCityPicker();
    });
    $('passwordForm').addEventListener('submit', changePassword);
    $('deleteAccount').addEventListener('click', deleteAccount);

    /* 设备 */
    $('qrBtn').addEventListener('click', createAuthCode);
    $('authBtn').addEventListener('click', bindDevices);
    $('discoverBtn').addEventListener('click', async function () {
      try {
        var data = await request('/api/v1/device/discover', { method: 'POST' });
        toast('已发现 ' + (data.count || 0) + ' 个设备');
        await loadDevices();
      } catch (err) { toast(err.message, true); }
    });

    /* 场景 */
    $('sceneCreate').addEventListener('click', createScene);

    /* 提醒与备忘 */
    $('remAdd').addEventListener('click', addReminder);
    $('memoAdd').addEventListener('click', addMemo);
    $('memoText').addEventListener('keydown', function (event) {
      if (event.key === 'Enter') { event.preventDefault(); addMemo(); }
    });

    /* 技能 */
    $('skillAdd').addEventListener('click', saveSkill);

    /* 历史 */
    $('historySearch').addEventListener('click', function () { loadHistory($('historyKeyword').value.trim()); });
    $('historyKeyword').addEventListener('keydown', function (event) {
      if (event.key === 'Enter') { event.preventDefault(); loadHistory($('historyKeyword').value.trim()); }
    });
    $('historyExport').addEventListener('click', exportHistory);
    $('historyClear').addEventListener('click', clearHistory);
  }

  function showLogin() {
    $('consoleView').classList.add('hidden');
    $('loginView').classList.remove('hidden');
    setLoginMode('login');
  }

  async function enterConsole() {
    var profile = await request('/api/v1/user/profile');
    state.profile = profile;
    state.username = profile.username || state.username || '用户';
    $('userBadge').textContent = '账号：' + state.username;
    $('loginView').classList.add('hidden');
    $('consoleView').classList.remove('hidden');
    try {
      var caps = await request('/api/v1/admin/capabilities');
      state.admin = !!caps.admin;
      state.tts = !!caps.tts;
      $('verBadge').textContent = 'v' + (caps.version || '—');
      $('connBadge').textContent = '已连接';
      $('connBadge').className = 'badge ok';
    } catch (err) { /* 能力自检失败不影响主流程 */ }
    setView('chat');
  }

  /* ------------------------------------------------------------------ */
  /* 对话测试                                                            */
  /* ------------------------------------------------------------------ */

  function appendBubble(role, text, tag) {
    var log = $('chatLog');
    var empty = log.querySelector('.empty');
    if (empty) empty.remove();
    var bubble = document.createElement('div');
    bubble.className = 'bubble ' + role;
    bubble.textContent = text;
    if (tag) {
      var label = document.createElement('span');
      label.className = 'tag';
      label.textContent = tag;
      bubble.appendChild(label);
    }
    log.appendChild(bubble);
    log.scrollTop = log.scrollHeight;
  }

  async function sendChat() {
    var input = $('chatInput');
    var text = input.value.trim();
    if (!text) { input.focus(); return; }
    input.value = '';
    appendBubble('user', text);
    $('chatSend').disabled = true;
    try {
      var data = await request('/api/v1/assistant/query', {
        method: 'POST', body: { text: text, conversation_id: state.conversationId }
      });
      state.conversationId = data.conversation_id || state.conversationId;
      state.lastAnswer = data.text || '';
      appendBubble('bot', data.text || '（空回答）',
        (data.intent_label || data.intent) + ' · ' + data.latency_ms + 'ms');
      $('chatMeta').textContent = state.conversationId
        ? '会话 ' + state.conversationId.slice(0, 8) : '新会话';
      if (data.actions && data.actions.length) loadDevices().catch(function () {});
    } catch (err) {
      appendBubble('bot', '请求失败：' + err.message);
    } finally {
      $('chatSend').disabled = false;
      input.focus();
    }
  }

  async function playAnswer() {
    if (!state.lastAnswer) { toast('还没有可播放的回答', true); return; }
    if (!state.tts) { toast('服务端未配置 TTS，当前仅支持文字回答', true); return; }
    try {
      var blob = await requestBlob('/api/v1/voice/synthesize?text=' + encodeURIComponent(state.lastAnswer.slice(0, 300)));
      new Audio(URL.createObjectURL(blob)).play();
    } catch (err) { toast(err.message, true); }
  }

  /* ------------------------------------------------------------------ */
  /* 资料配置                                                            */
  /* ------------------------------------------------------------------ */

  var cityDraft = null;
  var cityTouched = false;

  function joinLabel(names) {
    var parts = [];
    names.forEach(function (name) {
      if (name && parts[parts.length - 1] !== name) parts.push(name);
    });
    return parts.join('');
  }

  async function ensureRegions() {
    if (state.regions) return state.regions;
    var data = await request('/api/v1/regions');
    state.regions = data.provinces || [];
    state.regionIndex = null;
    return state.regions;
  }

  function indexRegions() {
    if (state.regionIndex) return state.regionIndex;
    var idx = { provinces: {}, cities: {}, districts: {} };
    (state.regions || []).forEach(function (province) {
      idx.provinces[province.code] = province;
      (province.cities || []).forEach(function (city) {
        idx.cities[city.code] = { province: province, city: city };
        (city.districts || []).forEach(function (district) {
          idx.districts[district.code] = { province: province, city: city, district: district };
        });
      });
    });
    state.regionIndex = idx;
    return idx;
  }

  function districtLabel(hit) {
    return joinLabel([hit.province.name, hit.city.name, hit.district.name]);
  }

  function findByText(idx, text) {
    var q = String(text || '').replace(/\s/g, '');
    if (!q) return null;
    var exact = null, loose = null;
    Object.keys(idx.districts).forEach(function (code) {
      var hit = idx.districts[code];
      var label = districtLabel(hit);
      if (!exact && (q === hit.district.name || q === hit.city.name ||
        q === hit.province.name || q === label)) exact = hit;
      else if (!loose && label.indexOf(q) >= 0) loose = hit;
    });
    return exact || loose;
  }

  function renderCityField() {
    var box = $('pfCityText');
    if (state.cityLabel) {
      box.textContent = state.cityLabel;
      box.className = 'picked';
    } else {
      box.textContent = '未选择，点击选择省 / 市 / 县区';
      box.className = 'placeholder';
    }
  }

  function applyProfileCity(profile) {
    state.cityCode = profile.city_code || '';
    state.cityLabel = '';
    var idx = indexRegions();
    var hit = state.cityCode ? idx.districts[state.cityCode] : null;
    if (hit) {
      state.cityLabel = districtLabel(hit);
    } else if (profile.city) {
      hit = findByText(idx, profile.city);
      if (hit) { state.cityCode = hit.district.code; state.cityLabel = districtLabel(hit); }
    }
    renderCityField();
  }

  function buildProvinceOptions() {
    $('cityProvince').innerHTML = (state.regions || []).map(function (province) {
      return '<option value="' + esc(province.code) + '">' + esc(province.name) + '</option>';
    }).join('');
  }

  function fillCities(provinceCode, cityCode) {
    var idx = indexRegions();
    var province = idx.provinces[provinceCode];
    var box = $('cityCity');
    if (!province) { box.innerHTML = ''; $('cityDistrict').innerHTML = ''; updateCityPreview(); return; }
    box.innerHTML = (province.cities || []).map(function (city) {
      return '<option value="' + esc(city.code) + '">' + esc(city.name) + '</option>';
    }).join('');
    if (cityCode) box.value = cityCode;
    fillDistricts(box.value);
  }

  function fillDistricts(cityCode, districtCode) {
    var idx = indexRegions();
    var pair = idx.cities[cityCode];
    var box = $('cityDistrict');
    if (!pair) { box.innerHTML = ''; updateCityPreview(); return; }
    box.innerHTML = (pair.city.districts || []).map(function (district) {
      return '<option value="' + esc(district.code) + '">' + esc(district.name) + '</option>';
    }).join('');
    if (districtCode) box.value = districtCode;
    updateCityPreview();
  }

  function updateCityPreview() {
    var idx = indexRegions();
    var hit = cityTouched ? idx.districts[$('cityDistrict').value] : null;
    cityDraft = hit ? { code: hit.district.code, label: districtLabel(hit) } : null;
    $('cityPreview').innerHTML = cityDraft
      ? '已选：<strong>' + esc(cityDraft.label) + '</strong>'
      : '未选择';
    $('cityConfirm').disabled = !cityDraft;
  }

  function selectByCode(code) {
    var idx = indexRegions();
    var hit = idx.districts[code];
    if (hit) {
      cityTouched = true;
      $('cityProvince').value = hit.province.code;
      fillCities(hit.province.code, hit.city.code);
      $('cityDistrict').value = code;
      updateCityPreview();
      return true;
    }
    var cityHit = idx.cities[code];
    if (cityHit) {
      $('cityProvince').value = cityHit.province.code;
      fillCities(cityHit.province.code, code);
      return true;
    }
    if (idx.provinces[code]) {
      $('cityProvince').value = code;
      fillCities(code);
      return true;
    }
    return false;
  }

  async function openCityPicker() {
    try {
      await ensureRegions();
    } catch (err) {
      toast('区划数据加载失败：' + err.message, true);
      return;
    }
    buildProvinceOptions();
    cityTouched = !!state.cityCode && !!(indexRegions().districts[state.cityCode]);
    if (state.cityCode && selectByCode(state.cityCode)) {
      /* 已按当前选择定位 */
    } else {
      fillCities($('cityProvince').value);
    }
    $('citySearch').value = '';
    $('cityResults').innerHTML = '';
    $('cityResults').classList.add('hidden');
    $('cityModal').classList.remove('hidden');
    setTimeout(function () { $('citySearch').focus(); }, 30);
  }

  function closeCityPicker() {
    $('cityModal').classList.add('hidden');
  }

  function confirmCity() {
    if (!cityDraft) { toast('请选择到县 / 区一级', true); return; }
    state.cityCode = cityDraft.code;
    state.cityLabel = cityDraft.label;
    renderCityField();
    closeCityPicker();
    toast('已选择 ' + cityDraft.label + '，保存后生效');
  }

  var citySearchTimer = 0;

  function onCitySearch() {
    var query = $('citySearch').value.trim();
    clearTimeout(citySearchTimer);
    if (!query) {
      $('cityResults').innerHTML = '';
      $('cityResults').classList.add('hidden');
      return;
    }
    citySearchTimer = setTimeout(async function () {
      try {
        var data = await request('/api/v1/regions/search?q=' + encodeURIComponent(query) + '&limit=30');
        renderCityResults(data.items || []);
      } catch (err) { toast(err.message, true); }
    }, 160);
  }

  function renderCityResults(items) {
    var box = $('cityResults');
    if (!items.length) {
      box.innerHTML = '<div class="search-item"><span>没有匹配的城市，换个关键字试试</span></div>';
      box.classList.remove('hidden');
      return;
    }
    box.innerHTML = items.map(function (item) {
      var path = item.district && item.district !== item.city
        ? item.province + ' · ' + item.city : item.province;
      return '<div class="search-item" data-code="' + esc(item.code) + '">' +
        '<span>' + esc(item.label || item.district || item.city) + '</span>' +
        '<span class="path">' + esc(path) + '</span></div>';
    }).join('');
    box.classList.remove('hidden');
  }

  function pickCityResult(code) {
    if (selectByCode(code)) $('cityResults').classList.add('hidden');
  }


  async function loadProfile() {
    var profile = await request('/api/v1/user/profile');
    state.profile = profile;
    try { await ensureRegions(); } catch (err) { toast('区划数据加载失败：' + err.message, true); }
    applyProfileCity(profile);
    $('pfLanguage').value = profile.language || 'zh-CN';
    $('pfVoice').value = profile.voice || '';
    $('pfWake').value = profile.wake_word || '';
    $('pfHotkey').value = profile.hotkey || '';
    $('pfPlaces').value = (profile.common_places || []).join(',');
    $('pfDndStart').value = profile.dnd_start || '';
    $('pfDndEnd').value = profile.dnd_end || '';
    $('pfChild').checked = !!profile.child_mode;
    $('pfTop').checked = !!profile.topmost;
    $('accountMeta').textContent = '账号：' + (profile.username || '—') +
      '　手机号：' + (profile.phone || '未绑定') +
      '　注册时间：' + fmtTime(profile.created_at);
    $('profileMsg').textContent = '';
  }

  async function saveProfile(event) {
    event.preventDefault();
    var places = $('pfPlaces').value.split(/[,，]/).map(function (item) { return item.trim(); })
      .filter(function (item) { return item; }).slice(0, 10);
    if (!state.cityCode) { toast('请先选择所在城市（省 / 市 / 县区）', true); return; }
    var body = {
      city: state.cityLabel || '',
      city_code: state.cityCode,
      language: $('pfLanguage').value,
      voice: $('pfVoice').value.trim(),
      wake_word: $('pfWake').value.trim(),
      hotkey: $('pfHotkey').value.trim(),
      common_places: places,
      dnd_start: $('pfDndStart').value.trim(),
      dnd_end: $('pfDndEnd').value.trim(),
      child_mode: $('pfChild').checked,
      topmost: $('pfTop').checked
    };
    var box = $('profileMsg');
    try {
      var updated = await request('/api/v1/user/profile', { method: 'PUT', body: body });
      state.profile = updated;
      box.textContent = '已保存，客户端下次登录会同步';
      box.className = 'msg inline ok';
      toast('配置已保存');
    } catch (err) {
      box.textContent = err.message;
      box.className = 'msg inline err';
    }
  }

  async function changePassword(event) {
    event.preventDefault();
    var oldPassword = $('oldPwd').value;
    var newPassword = $('newPwd').value;
    var confirm = $('newPwd2').value;
    var box = $('pwdMsg');
    if (!oldPassword || !newPassword) { box.textContent = '请填写当前密码和新密码'; box.className = 'msg inline err'; return; }
    if (newPassword.length < 6) { box.textContent = '新密码至少 6 位'; box.className = 'msg inline err'; return; }
    if (newPassword !== confirm) { box.textContent = '两次输入的新密码不一致'; box.className = 'msg inline err'; return; }
    try {
      await request('/api/v1/auth/password', {
        method: 'PUT',
        body: { old_password: oldPassword, new_password: newPassword, confirm_password: confirm }
      });
      box.textContent = '密码已修改，请用新密码重新登录';
      box.className = 'msg inline ok';
      $('oldPwd').value = ''; $('newPwd').value = ''; $('newPwd2').value = '';
    } catch (err) {
      box.textContent = err.message;
      box.className = 'msg inline err';
    }
  }

  async function deleteAccount() {
    if (!window.confirm('确定注销当前账号？账号、设备授权、历史、提醒、技能都会被删除，且不可恢复。')) return;
    try {
      await request('/api/v1/user/account', { method: 'DELETE' });
      clearAuth();
      showLogin();
      loginMessage('账号已注销');
    } catch (err) { toast(err.message, true); }
  }

  /* ------------------------------------------------------------------ */
  /* 设备管理                                                            */
  /* ------------------------------------------------------------------ */

  async function createAuthCode() {
    try {
      var data = await request('/api/v1/device/qr');
      $('authCode').value = data.code || '';
      $('authHint').textContent = '授权码 ' + data.code + '，' +
        Math.round((data.expires_in || 300) / 60) + ' 分钟内有效；真实环境会替换为米家扫码。';
      toast('已生成授权码 ' + data.code);
    } catch (err) { toast(err.message, true); }
  }

  async function bindDevices() {
    var code = $('authCode').value.trim();
    if (!code) { toast('请先获取或输入授权码', true); return; }
    try {
      var data = await request('/api/v1/device/auth', { method: 'POST', body: { code: code } });
      toast('授权成功，已绑定 ' + (data.devices || []).length + ' 个设备');
      $('authHint').textContent = '已授权（范围：' + (data.scope || 'local-lan') + '）';
      await loadDevices();
    } catch (err) { toast(err.message, true); }
  }

  async function loadDevices() {
    var devices = await request('/api/v1/device/list');
    state.devices = devices || [];
    renderDevices();
  }

  var TYPE_LABELS = {
    light: '灯光', ac: '空调', purifier: '空气净化器', robot: '扫地机器人',
    tv: '电视', curtain: '窗帘', humidifier: '加湿器', speaker: '音箱',
    switch: '开关/插座', fan: '风扇', water_heater: '热水器'
  };

  function deviceCard(device) {
    var caps = device.capabilities || [];
    var st = device.state || {};
    var online = device.online !== false;
    var authorized = device.authorized !== false;
    var lock = authorized ? '' : ' disabled';
    var rows = '';

    if (caps.indexOf('brightness') >= 0) {
      rows += '<div class="ctl-row"><span>亮度</span>' +
        '<input type="range" min="1" max="100" value="' + (st.brightness != null ? st.brightness : 60) + '"' + lock +
        ' data-slider="brightness" data-id="' + device.id + '">' +
        '<span class="val" data-label="' + device.id + '-brightness">' +
        (st.brightness != null ? st.brightness + '%' : '—') + '</span></div>';
    }
    if (caps.indexOf('temperature') >= 0) {
      rows += '<div class="ctl-row"><span>温度</span>' +
        '<button class="temp-btn" type="button" data-step="-1" data-id="' + device.id + '"' + lock + '>−</button>' +
        '<span class="temp-val" data-temp="' + device.id + '">' +
        (st.temperature != null ? st.temperature + '℃' : '—') + '</span>' +
        '<button class="temp-btn" type="button" data-step="1" data-id="' + device.id + '"' + lock + '>+</button></div>';
    }
    if (caps.indexOf('volume') >= 0) {
      rows += '<div class="ctl-row"><span>音量</span>' +
        '<input type="range" min="0" max="100" value="' + (st.volume != null ? st.volume : 40) + '"' + lock +
        ' data-slider="volume" data-id="' + device.id + '">' +
        '<span class="val" data-label="' + device.id + '-volume">' +
        (st.volume != null ? st.volume + '%' : '—') + '</span></div>';
    }
    if (device.modes && device.modes.length) {
      rows += '<div class="ctl-row"><span>模式</span><select data-mode="1" data-id="' + device.id + '"' + lock + '>' +
        device.modes.map(function (mode) {
          return '<option' + (st.mode === mode ? ' selected' : '') + '>' + esc(mode) + '</option>';
        }).join('') + '</select></div>';
    }

    var stateClass = !online ? 'offline' : (st.on ? 'on' : 'off');
    var stateText = !online ? '离线' : (st.on ? '开启' : '关闭');
    var sourcePill = device.source === 'ha'
      ? '<span class="pill ha">HA</span>'
      : '<span class="pill demo">演示</span>';

    return '<div class="device-card' + (device.source === 'ha' ? ' real' : '') + '">' +
      '<div class="device-head"><div><div class="device-name">' + esc(device.name) + sourcePill + '</div>' +
      '<div class="device-sub">' + esc(device.room || '') + ' · ' +
      esc(TYPE_LABELS[device.type] || device.type || '设备') +
      (device.source === 'ha' ? ' · ' + esc(device.entity_id || '') : '') +
      (authorized ? '' : ' · 未授权') + '</div></div>' +
      '<span class="device-state ' + stateClass + '">' + stateText + '</span></div>' +
      '<div class="device-body">' +
      '<div class="actions">' +
      '<button class="ghost small" type="button" data-on="' + device.id + '"' + lock + '>开启</button>' +
      '<button class="ghost small" type="button" data-off="' + device.id + '"' + lock + '>关闭</button>' +
      '</div>' + rows + '</div></div>';
  }

  function renderDevices() {
    var box = $('deviceList');
    if (!state.devices.length) {
      box.innerHTML = '<div class="empty">还没有设备，先点击「获取授权码」并授权绑定。</div>';
      return;
    }
    box.innerHTML = state.devices.map(deviceCard).join('');
    bindDeviceEvents();
  }

  async function sendControl(deviceId, action, value) {
    try {
      var body = { device_id: deviceId, action: action };
      if (value !== undefined) body.value = value;
      var data = await request('/api/v1/device/control', { method: 'POST', body: body });
      toast(data.message || '已执行');
      await loadDevices();
    } catch (err) { toast(err.message, true); }
  }

  function bindDeviceEvents() {
    var box = $('deviceList');
    Array.prototype.forEach.call(box.querySelectorAll('[data-on]'), function (button) {
      button.addEventListener('click', function () { sendControl(button.dataset.on, 'on'); });
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-off]'), function (button) {
      button.addEventListener('click', function () { sendControl(button.dataset.off, 'off'); });
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-step]'), function (button) {
      button.addEventListener('click', function () {
        var device = state.devices.filter(function (item) { return item.id === button.dataset.id; })[0];
        var current = device && device.state && device.state.temperature;
        if (current == null) current = 26;
        sendControl(button.dataset.id, 'set', Math.max(16, Math.min(32, current + Number(button.dataset.step))));
      });
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-slider]'), function (slider) {
      slider.addEventListener('input', function () {
        var label = box.querySelector('[data-label="' + slider.dataset.id + '-' + slider.dataset.slider + '"]');
        if (label) label.textContent = slider.value + '%';
      });
      slider.addEventListener('change', function () {
        sendControl(slider.dataset.id, 'set', Number(slider.value));
      });
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-mode]'), function (select) {
      select.addEventListener('change', function () { sendControl(select.dataset.id, 'set', select.value); });
    });
  }

  /* ------------------------------------------------------------------ */
  /* 场景联动                                                            */
  /* ------------------------------------------------------------------ */

  async function loadScenes() {
    var devices = state.devices.length ? state.devices : await request('/api/v1/device/list');
    state.devices = devices || [];
    var editor = $('sceneActions');
    editor.innerHTML = state.devices.map(function (device) {
      return '<label class="scene-line"><input type="checkbox" data-device="' + device.id + '">' +
        '<span>' + esc(device.name) + '</span>' +
        '<select data-action="' + device.id + '"><option value="on">开启</option><option value="off">关闭</option></select>' +
        '</label>';
    }).join('') || '<div class="empty">还没有可用设备</div>';

    var scenes = await request('/api/v1/scenes');
    renderScenes(scenes || []);
  }

  function renderScenes(scenes) {
    var box = $('sceneList');
    if (!scenes.length) { box.innerHTML = '<div class="empty">还没有场景</div>'; return; }
    box.innerHTML = scenes.map(function (scene) {
      var actions = scene.actions || [];
      return '<div class="list-item"><div>' +
        '<div class="title">' + esc(scene.name) + (scene.builtin ? ' <span class="badge">内置</span>' : '') + '</div>' +
        '<div class="sub">' + actions.length + ' 个设备动作</div></div>' +
        '<div class="list-actions">' +
        '<button class="ghost small" type="button" data-run="' + scene.id + '">执行</button>' +
        (scene.builtin ? '' : '<button class="danger-btn" type="button" data-del="' + scene.id + '">删除</button>') +
        '</div></div>';
    }).join('');

    Array.prototype.forEach.call(box.querySelectorAll('[data-run]'), function (button) {
      button.addEventListener('click', async function () {
        try {
          var result = await request('/api/v1/scenes/' + button.dataset.run + '/execute', { method: 'POST' });
          toast(result.message || '场景已执行');
          await loadDevices();
        } catch (err) { toast(err.message, true); }
      });
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-del]'), function (button) {
      button.addEventListener('click', async function () {
        if (!window.confirm('删除该场景？')) return;
        try {
          await request('/api/v1/scenes/' + button.dataset.del, { method: 'DELETE' });
          toast('场景已删除');
          await loadScenes();
        } catch (err) { toast(err.message, true); }
      });
    });
  }

  async function createScene() {
    var name = $('sceneName').value.trim();
    var box = $('sceneMsg');
    if (!name) { box.textContent = '请填写场景名称'; box.className = 'msg inline err'; return; }
    var actions = [];
    Array.prototype.forEach.call($('sceneActions').querySelectorAll('input[type="checkbox"]:checked'), function (check) {
      var deviceId = check.dataset.device;
      var select = $('sceneActions').querySelector('select[data-action="' + deviceId + '"]');
      actions.push({ device_id: deviceId, action: select ? select.value : 'on' });
    });
    if (!actions.length) { box.textContent = '请至少勾选一个设备'; box.className = 'msg inline err'; return; }
    try {
      await request('/api/v1/scenes', { method: 'POST', body: { name: name, actions: actions } });
      box.textContent = '场景已创建';
      box.className = 'msg inline ok';
      $('sceneName').value = '';
      await loadScenes();
    } catch (err) {
      box.textContent = err.message;
      box.className = 'msg inline err';
    }
  }

  /* ------------------------------------------------------------------ */
  /* 提醒与备忘                                                          */
  /* ------------------------------------------------------------------ */

  async function loadReminders() {
    var reminders = await request('/api/v1/reminders');
    var box = $('reminderList');
    if (!reminders || !reminders.length) {
      box.innerHTML = '<div class="empty">没有待触发的提醒</div>';
    } else {
      box.innerHTML = reminders.map(function (item) {
        return '<div class="list-item"><div><div class="title">' + esc(item.text) + '</div>' +
          '<div class="sub">' + fmtTime(item.due_at) + ' · ' + esc(item.status || 'pending') + '</div></div>' +
          '<div class="list-actions">' +
          '<button class="ghost small" type="button" data-snooze="' + item.id + '">稍后 5 分钟</button>' +
          '<button class="danger-btn" type="button" data-remdel="' + item.id + '">删除</button>' +
          '</div></div>';
      }).join('');
      Array.prototype.forEach.call(box.querySelectorAll('[data-snooze]'), function (button) {
        button.addEventListener('click', async function () {
          try {
            await request('/api/v1/reminders/' + button.dataset.snooze + '/snooze?minutes=5', { method: 'POST' });
            toast('已延后 5 分钟');
            await loadReminders();
          } catch (err) { toast(err.message, true); }
        });
      });
      Array.prototype.forEach.call(box.querySelectorAll('[data-remdel]'), function (button) {
        button.addEventListener('click', async function () {
          try {
            await request('/api/v1/reminders/' + button.dataset.remdel, { method: 'DELETE' });
            await loadReminders();
          } catch (err) { toast(err.message, true); }
        });
      });
    }
    await loadMemos();
  }

  async function loadMemos() {
    var memos = await request('/api/v1/memos');
    var box = $('memoList');
    if (!memos || !memos.length) { box.innerHTML = '<div class="empty">没有待办</div>'; return; }
    box.innerHTML = memos.map(function (memo) {
      return '<div class="list-item"><div><div class="title">' + esc(memo.content) + '</div>' +
        '<div class="sub">' + (memo.done ? '已完成' : '待办 · ' + fmtTime(memo.created_at)) + '</div></div>' +
        '<div class="list-actions">' +
        (memo.done ? '' : '<button class="ghost small" type="button" data-done="' + memo.id + '">完成</button>') +
        '<button class="danger-btn" type="button" data-memodel="' + memo.id + '">删除</button>' +
        '</div></div>';
    }).join('');

    Array.prototype.forEach.call(box.querySelectorAll('[data-done]'), function (button) {
      button.addEventListener('click', async function () {
        var memo = memos.filter(function (item) { return item.id === button.dataset.done; })[0];
        try {
          await request('/api/v1/memos/' + button.dataset.done, {
            method: 'PUT', body: { content: memo ? memo.content : '', done: true }
          });
          await loadMemos();
        } catch (err) { toast(err.message, true); }
      });
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-memodel]'), function (button) {
      button.addEventListener('click', async function () {
        try {
          await request('/api/v1/memos/' + button.dataset.memodel, { method: 'DELETE' });
          await loadMemos();
        } catch (err) { toast(err.message, true); }
      });
    });
  }

  async function addReminder() {
    var text = $('remText').value.trim();
    var time = $('remTime').value;
    var box = $('remMsg');
    if (!text) { box.textContent = '请填写提醒内容'; box.className = 'msg inline err'; return; }
    var body = { text: text };
    if (time) body.due_at = time.length === 16 ? time + ':00' : time;
    try {
      await request('/api/v1/reminders', { method: 'POST', body: body });
      box.textContent = '提醒已创建';
      box.className = 'msg inline ok';
      $('remText').value = ''; $('remTime').value = '';
      await loadReminders();
    } catch (err) {
      box.textContent = err.message;
      box.className = 'msg inline err';
    }
  }

  async function addMemo() {
    var input = $('memoText');
    var text = input.value.trim();
    if (!text) return;
    try {
      await request('/api/v1/memos', { method: 'POST', body: { content: text } });
      input.value = '';
      await loadMemos();
    } catch (err) { toast(err.message, true); }
  }

  /* ------------------------------------------------------------------ */
  /* 自定义技能                                                          */
  /* ------------------------------------------------------------------ */

  async function loadSkills() {
    var skills = await request('/api/v1/skills');
    var box = $('skillList');
    if (!skills || !skills.length) { box.innerHTML = '<div class="empty">还没有自定义技能</div>'; return; }
    box.innerHTML = skills.map(function (skill) {
      return '<div class="list-item"><div><div class="title">' + esc(skill.question) + '</div>' +
        '<div class="sub">' + esc(skill.answer) + '</div></div>' +
        '<div class="list-actions">' +
        '<button class="ghost small" type="button" data-toggle="' + skill.id + '">' +
        (skill.enabled ? '停用' : '启用') + '</button>' +
        '<button class="danger-btn" type="button" data-skilldel="' + skill.id + '">删除</button>' +
        '</div></div>';
    }).join('');

    Array.prototype.forEach.call(box.querySelectorAll('[data-toggle]'), function (button) {
      button.addEventListener('click', async function () {
        var skill = skills.filter(function (item) { return item.id === button.dataset.toggle; })[0];
        try {
          await request('/api/v1/skills/' + skill.id, {
            method: 'PUT',
            body: { question: skill.question, answer: skill.answer, enabled: !skill.enabled }
          });
          await loadSkills();
        } catch (err) { toast(err.message, true); }
      });
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-skilldel]'), function (button) {
      button.addEventListener('click', async function () {
        try {
          await request('/api/v1/skills/' + button.dataset.skilldel, { method: 'DELETE' });
          await loadSkills();
        } catch (err) { toast(err.message, true); }
      });
    });
  }

  async function saveSkill() {
    var question = $('skillQ').value.trim();
    var answer = $('skillA').value.trim();
    var box = $('skillMsg');
    if (!question || !answer) { box.textContent = '问法和回答都不能为空'; box.className = 'msg inline err'; return; }
    try {
      await request('/api/v1/skills', { method: 'POST', body: { question: question, answer: answer } });
      box.textContent = '技能已保存';
      box.className = 'msg inline ok';
      $('skillQ').value = ''; $('skillA').value = '';
      await loadSkills();
    } catch (err) {
      box.textContent = err.message;
      box.className = 'msg inline err';
    }
  }

  /* ------------------------------------------------------------------ */
  /* 指令历史                                                            */
  /* ------------------------------------------------------------------ */

  async function loadHistory(keyword) {
    var path = '/api/v1/history?limit=100';
    if (keyword) path += '&keyword=' + encodeURIComponent(keyword);
    var rows = await request(path);
    var body = $('historyTable').querySelector('tbody');
    if (!rows || !rows.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">没有记录</td></tr>';
      return;
    }
    body.innerHTML = rows.map(function (row) {
      return '<tr><td>' + fmtTime(row.created_at) + '</td><td>' + esc(row.recognized_text || row.text || '') +
        '</td><td>' + esc(row.intent || '') + '</td><td>' + esc((row.answer || '').slice(0, 80)) +
        '</td><td>' + (row.latency_ms != null ? row.latency_ms + 'ms' : '—') + '</td></tr>';
    }).join('');
  }

  async function exportHistory() {
    try {
      var blob = await requestBlob('/api/v1/history/export');
      var url = URL.createObjectURL(blob);
      var link = document.createElement('a');
      link.href = url;
      link.download = 'dxa-history.csv';
      link.click();
      setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
      toast('已导出 CSV');
    } catch (err) { toast(err.message, true); }
  }

  async function clearHistory() {
    if (!window.confirm('清空当前账号的全部指令历史？')) return;
    try {
      var data = await request('/api/v1/history', { method: 'DELETE' });
      toast('已清除 ' + (data.deleted || 0) + ' 条记录');
      await loadHistory($('historyKeyword').value.trim());
    } catch (err) { toast(err.message, true); }
  }

  /* ------------------------------------------------------------------ */
  /* 系统配置（第三方能力 + 设备接入）                                     */
  /* ------------------------------------------------------------------ */

  var SETTINGS_HINTS = {
    llm: '用于开放问答，接口需兼容 OpenAI Chat Completions。留空则只用内置规则回答，不联网。',
    asr: '录音转文字，需填写兼容 OpenAI Whisper 的接口。推荐：硅基流动 SenseVoiceSmall（国内直连、长期免费需实名，地址 https://api.siliconflow.cn/v1）；备选 Groq whisper-large-v3-turbo（免费 2000 次/天，地址 https://api.groq.com/openai/v1）。',
    tts: '把回答合成语音。填「接口地址 + Key + 模型」走第三方（OpenAI /audio/speech 兼容，如硅基流动 CosyVoice）；三项留空则自动使用内置免费 Edge 语音（无需注册，需要服务端能联网）。',
    sms: '手机验证码登录。填网关地址即走真实短信；没有网关时可开「开发模式」，验证码随接口返回，便于自用。',
    traffic: '路况查询接口（兼容「城市 + 道路 + key」的 JSON 网关）。留空时按工作日高峰时段估算。',
    ha: '接入 Home Assistant 的真实设备。在 HA「个人中心 → 安全 → 长期访问令牌」创建令牌，填到这里并勾选「启用」，保存后点「同步实体」。同步完成后设备会出现在「设备管理」并标记 HA。',
    devices: '内置演示设备仅供界面演示，状态是模拟的。接入真实设备后建议关掉，避免语音指令落到假设备上。'
  };

  async function loadSettings(noticeGroup, noticeText) {
    var box = $('settingsGroups');
    var denied = $('settingsDenied');
    try {
      var data = await request('/api/v1/admin/settings');
      denied.classList.add('hidden');
      var order = data.order || Object.keys(data.groups || {});
      box.innerHTML = order.map(function (group) {
        return settingsCard(group, data.groups[group]);
      }).join('');
      bindSettingsEvents();
      if (noticeGroup) groupMsg(noticeGroup, noticeText || '已保存并生效');
    } catch (err) {
      if (err.status === 403) {
        box.innerHTML = '';
        denied.classList.remove('hidden');
      } else {
        toast(err.message, true);
      }
    }
  }

  function settingsCard(group, spec) {
    if (!spec) return '';
    var values = spec.values || {};
    var fields = Object.keys(spec.fields || {}).map(function (name) {
      var field = spec.fields[name];
      var id = 'st-' + group + '-' + name;
      if (field.type === 'bool') {
        return '<div class="field check"><label><input id="' + id + '" type="checkbox" data-field="' + name +
          '" data-kind="bool"' + (values[name] ? ' checked' : '') + '> ' + esc(field.label) + '</label></div>';
      }
      var type = field.secret ? 'password' : (field.type === 'int' ? 'number' : 'text');
      var placeholder = field.secret
        ? (values['has_' + name] ? '已配置，留空不修改' : '未配置')
        : (field.placeholder || '');
      var pill = field.secret && values['has_' + name] ? ' <span class="pill on">已配置</span>' : '';
      var valueAttr = field.secret ? '' : ' value="' + esc(values[name] == null ? '' : values[name]) + '"';
      return '<div class="field"><label for="' + id + '">' + esc(field.label) + pill + '</label>' +
        '<input id="' + id + '" type="' + type + '" data-field="' + name + '" data-kind="' +
        (field.type || 'text') + '" data-secret="' + (field.secret ? '1' : '0') + '"' +
        ' placeholder="' + esc(placeholder) + '"' + valueAttr + '></div>';
    }).join('');

    var extra = group === 'ha'
      ? '<button class="ghost small" type="button" data-ha-sync="1">同步实体</button>'
      : '';
    return '<div class="card" data-group="' + group + '">' +
      '<div class="card-head"><h3>' + esc(spec.label) + '</h3>' + extra + '</div>' +
      '<p class="meta">' + esc(SETTINGS_HINTS[group] || '') + '</p>' +
      '<div class="grid">' + fields + '</div>' +
      '<div class="actions"><button class="primary small" type="button" data-save="' + group + '">保存</button>' +
      '<button class="ghost small" type="button" data-test="' + group + '">测试连接</button>' +
      '<span class="msg inline" data-msg="' + group + '"></span></div>' +
      '</div>';
  }

  function collectGroup(group) {
    var card = document.querySelector('#settingsGroups .card[data-group="' + group + '"]');
    var body = {};
    if (!card) return body;
    Array.prototype.forEach.call(card.querySelectorAll('[data-field]'), function (el) {
      var name = el.dataset.field;
      if (el.dataset.kind === 'bool') { body[name] = !!el.checked; return; }
      var value = el.value;
      if (el.dataset.secret === '1') {
        if (value) body[name] = value;
        return;
      }
      if (el.dataset.kind === 'int') {
        body[name] = value === '' ? 0 : parseInt(value, 10);
      } else {
        body[name] = value;
      }
    });
    return body;
  }

  function groupMsg(group, text, isError) {
    var el = document.querySelector('#settingsGroups [data-msg="' + group + '"]');
    if (!el) { toast(text, isError); return; }
    el.textContent = text;
    el.className = 'msg inline' + (isError ? ' err' : ' ok');
  }

  function bindSettingsEvents() {
    Array.prototype.forEach.call($('settingsGroups').querySelectorAll('[data-save]'), function (button) {
      button.addEventListener('click', async function () {
        var group = button.dataset.save;
        button.disabled = true;
        groupMsg(group, '保存中…');
        try {
          await request('/api/v1/admin/settings/' + group, { method: 'PUT', body: collectGroup(group) });
          await loadSettings(group, '已保存并生效');
          toast('配置已保存');
        } catch (err) {
          groupMsg(group, err.message, true);
        } finally {
          button.disabled = false;
        }
      });
    });

    Array.prototype.forEach.call($('settingsGroups').querySelectorAll('[data-test]'), function (button) {
      button.addEventListener('click', async function () {
        var group = button.dataset.test;
        button.disabled = true;
        groupMsg(group, '测试中…');
        try {
          var result = await request('/api/v1/admin/settings/' + group + '/test', { method: 'POST' });
          groupMsg(group, result.message || (result.ok ? '正常' : '失败'), !result.ok);
        } catch (err) {
          groupMsg(group, err.message, true);
        } finally {
          button.disabled = false;
        }
      });
    });

    Array.prototype.forEach.call($('settingsGroups').querySelectorAll('[data-ha-sync]'), function (button) {
      button.addEventListener('click', async function () {
        button.disabled = true;
        groupMsg('ha', '正在从 Home Assistant 拉取实体…');
        try {
          var result = await request('/api/v1/admin/settings/ha/sync', { method: 'POST' });
          var parts = Object.keys(result.domains || {}).map(function (key) {
            return (TYPE_LABELS[key] || key) + ' ' + result.domains[key];
          });
          groupMsg('ha', '已同步 ' + result.count + ' 个可控设备 / 共 ' + result.total_entities +
            ' 个实体' + (parts.length ? '（' + parts.join('，') + '）' : '') +
            '，已加入「设备管理」');
          await loadDevices();
          toast('HA 设备已同步');
        } catch (err) {
          groupMsg('ha', err.message, true);
        } finally {
          button.disabled = false;
        }
      });
    });
  }

  /* ------------------------------------------------------------------ */
  /* 系统运维                                                            */
  /* ------------------------------------------------------------------ */

  async function loadOps() {
    var denied = $('opsDenied');
    var bodyBox = $('opsBody');
    try {
      var overview = await request('/api/v1/admin/overview');
      denied.classList.add('hidden');
      bodyBox.classList.remove('hidden');
      $('opsCards').innerHTML = [
        ['注册用户', overview.users],
        ['指令总数', overview.commands],
        ['今日指令', overview.commands_today],
        ['成功率', (overview.success_rate || 0) + '%'],
        ['平均耗时', (overview.avg_latency_ms || 0) + 'ms'],
        ['P95', (overview.p95_latency_ms || 0) + 'ms'],
        ['运行时长', Math.round((overview.uptime_seconds || 0) / 60) + ' 分钟']
      ].map(function (pair) {
        return '<div class="stat"><div class="label">' + pair[0] + '</div><div class="value">' + pair[1] + '</div></div>';
      }).join('');

      var caps = await request('/api/v1/admin/capabilities');
      state.admin = !!caps.admin;
      var labels = { llm: '大模型', asr: '语音识别', tts: '语音合成', sms: '短信网关', traffic: '路况数据' };
      $('capList').innerHTML = Object.keys(labels).map(function (key) {
        var on = key === 'sms' ? !!(caps.sms || caps.sms_dev_mode) : !!caps[key];
        var text = (key === 'sms' && !caps.sms && caps.sms_dev_mode) ? '开发模式' : (on ? '已配置' : '未配置');
        if (key === 'tts' && caps.tts_engine === 'edge') text = '内置免费';
        return '<span class="cap ' + (on ? 'on' : 'off') + '">' + labels[key] + '：' + text + '</span>';
      }).join('') + '<span class="cap on">设备目录：' + (caps.devices || 0) + ' 个</span>' +
        '<span class="cap on">内置场景：' + (caps.builtin_scenes || 0) + ' 个</span>';

      var alerts = await request('/api/v1/admin/alerts');
      renderAlerts(alerts || []);
      $('metricsBox').textContent = await request('/api/v1/admin/metrics', { text: true });
    } catch (err) {
      if (err.status === 403) {
        denied.classList.remove('hidden');
        bodyBox.classList.add('hidden');
      } else {
        toast(err.message, true);
      }
    }
  }

  function renderAlerts(alerts) {
    var box = $('alertList');
    if (!alerts.length) { box.innerHTML = '<div class="empty">没有告警</div>'; return; }
    box.innerHTML = alerts.map(function (alert) {
      var level = alert.level || 'info';
      var levelText = { info: '提示', warning: '警告', error: '错误' }[level] || level;
      var alertId = String(alert.id || '');
      var resolvable = /^[0-9a-f]{32}$/i.test(alertId);
      return '<div class="list-item"><div><div class="title">' + esc(levelText) + ' · ' + esc(alert.message) + '</div>' +
        '<div class="sub">' + fmtTime(alert.created_at) + (alert.resolved ? ' · 已处理' : '') + '</div></div>' +
        '<div class="list-actions">' +
        (alert.resolved || !resolvable ? '' :
          '<button class="ghost small" type="button" data-resolve="' + alert.id + '">标记处理</button>') +
        '</div></div>';
    }).join('');

    Array.prototype.forEach.call(box.querySelectorAll('[data-resolve]'), function (button) {
      button.addEventListener('click', async function () {
        try {
          await request('/api/v1/admin/alerts/' + button.dataset.resolve + '/resolve', { method: 'POST' });
          await loadOps();
        } catch (err) { toast(err.message, true); }
      });
    });
  }

  /* ------------------------------------------------------------------ */
  /* 启动                                                                */
  /* ------------------------------------------------------------------ */

  async function boot() {
    setupLogin();
    setupConsole();

    fetch('/healthz').then(function (res) { return res.json(); }).then(function (data) {
      $('dot').className = 'dot ok';
      $('statusText').textContent = '服务端已连接 · v' + (data.version || '');
      $('verBadge').textContent = 'v' + (data.version || '');
    }).catch(function () {
      $('dot').className = 'dot bad';
      $('statusText').textContent = '服务端连接异常';
      $('connBadge').textContent = '连接异常';
      $('connBadge').className = 'badge bad';
    });

    state.token = localStorage.getItem('dxa_token') || '';
    state.refresh = localStorage.getItem('dxa_refresh') || '';
    state.username = localStorage.getItem('dxa_user') || '';
    if (!state.token) { showLogin(); return; }

    try {
      await enterConsole();
    } catch (err) {
      clearAuth();
      showLogin();
    }
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
