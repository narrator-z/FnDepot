(function () {
  'use strict';
  var PREFIX = '/app/agents-anywhere';
  function $(id) { return document.getElementById(id); }
  function api(path, options) {
    return fetch(PREFIX + path, Object.assign({ credentials: 'same-origin' }, options || {})).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) { throw new Error((data && data.message) || ('HTTP ' + r.status)); }
        return data;
      });
    });
  }
  function setStatus(s) {
    var pill = $('statusPill');
    pill.textContent = s.running ? '运行中' : '已停止';
    pill.className = 'pill ' + (s.running ? 'ok' : 'bad');
    $('publicUrl').textContent = s.public_url || '—';
    $('publicUrl').href = s.public_url || '#';
    $('apiUrl').textContent = s.api_url || '—';
    var extras = (s.allowed_origins || []).filter(function (o) { return o !== s.canonical_origin; });
    var originsRow = $('originsRow');
    if (extras.length) {
      originsRow.style.display = '';
      $('origins').textContent = extras.join('  ·  ');
    } else {
      originsRow.style.display = 'none';
    }
    $('setupToken').textContent = s.setup_token || '—';
    var caRow = $('caRow');
    if (s.ca_url) {
      caRow.style.display = '';
      $('caLink').href = s.ca_url;
    } else {
      caRow.style.display = 'none';
    }
    var box = $('components');
    box.innerHTML = '';
    (s.components || []).forEach(function (c) {
      var el = document.createElement('div');
      el.className = 'comp';
      var dot = document.createElement('span');
      dot.className = 'dot ' + c.state;
      var text = document.createElement('div');
      var name = document.createElement('div');
      name.className = 'name';
      name.textContent = c.label;
      var meta = document.createElement('div');
      meta.className = 'meta';
      meta.textContent = (c.state === 'running' ? '运行中' : c.state === 'failed' ? '异常退出' : '未运行') + (c.pid ? ' · PID ' + c.pid : '');
      text.appendChild(name);
      text.appendChild(meta);
      el.appendChild(dot);
      el.appendChild(text);
      box.appendChild(el);
    });
    var warn = $('warnings');
    warn.innerHTML = '';
    (s.warnings || []).forEach(function (w) {
      var d = document.createElement('div');
      d.textContent = '⚠ ' + w;
      warn.appendChild(d);
    });
  }
  function refresh() {
    api('/api/status').then(setStatus).catch(function (e) {
      var pill = $('statusPill');
      pill.textContent = '无法获取状态';
      pill.className = 'pill bad';
      var warn = $('warnings');
      warn.innerHTML = '';
      var d = document.createElement('div');
      d.textContent = '⚠ ' + e.message;
      warn.appendChild(d);
    });
  }
  function loadLogs() {
    var name = $('logName').value;
    api('/api/logs?name=' + encodeURIComponent(name) + '&lines=200').then(function (data) {
      $('logView').textContent = data.text || '(空)';
      $('logView').scrollTop = $('logView').scrollHeight;
    }).catch(function (e) {
      $('logView').textContent = '读取日志失败: ' + e.message;
    });
  }
  function action(path, label) {
    if (!window.confirm('确认' + label + ' Agents Anywhere 应用？')) { return; }
    api(path, { method: 'POST' }).then(function () {
      setTimeout(refresh, 1500);
    }).catch(function (e) { window.alert(e.message); });
  }
  $('copyToken').addEventListener('click', function () {
    var token = $('setupToken').textContent || '';
    if (!token || token === '—') { return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(token).then(function () { $('copyToken').textContent = '已复制'; setTimeout(function () { $('copyToken').textContent = '复制'; }, 1500); });
    } else {
      window.prompt('复制初始化口令', token);
    }
  });
  $('btnLogs').addEventListener('click', loadLogs);
  $('logName').addEventListener('change', loadLogs);
  $('btnRestart').addEventListener('click', function () { action('/api/restart', '重启'); });
  $('btnStop').addEventListener('click', function () { action('/api/stop', '停止'); });
  refresh();
  loadLogs();
  setInterval(refresh, 5000);
  setInterval(loadLogs, 15000);
})();
