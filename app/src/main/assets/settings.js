// 상단 상태 패널과 설정 화면. 네이티브 CampusSettings 브리지와 JSON으로 통신합니다.
(() => {
    const sheet = byId('settings');
    const clock = new Intl.DateTimeFormat('ko-KR', {timeZone: 'Asia/Seoul', hour: '2-digit', minute: '2-digit'});
    const STATE_LABEL = {sent: '전송됨', pending: '대기', retry: '재시도 대기', dropped: '버려짐', expired: '만료'};
    let settings = {}, pollTimer, toastTimer;

    const parse = text => { try { return JSON.parse(text) || {}; } catch { return {}; } };
    const readStatus = () => parse(CampusSettings.status());
    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }
    function ago(ms) {
        if (!ms) return '없음';
        const seconds = Math.max(0, Math.round((Date.now() - ms) / 1000));
        if (seconds < 10) return '방금';
        if (seconds < 60) return seconds + '초 전';
        if (seconds < 3600) return Math.floor(seconds / 60) + '분 전';
        return clock.format(ms);
    }
    function setDot(id, state) { byId(id).className = 'dot' + (state ? ' ' + state : ''); }
    function toast(text) {
        const box = byId('toast');
        box.textContent = text;
        box.hidden = false;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { box.hidden = true; }, 1600);
    }

    window.showToast = toast;   // 지도 화면(ui.js)의 짧은 알림에도 씁니다.

    // ---- 상태 요약: 상단 패널 칩 + 설정 화면 ----
    function collectionSummary(c) {
        if (c.mode === 'ambient') return {state: 'ok', chip: '자동 수집 · ' + c.saved + '건'};
        if (c.mode === 'route') return {state: 'ok', chip: '경로 수집 · ' + c.saved + '건'};
        if (!c.permissions) return {state: 'wait', chip: '수집 권한 필요'};
        if (c.message && !/중단|종료|마쳤/.test(c.message)) return {state: 'wait', chip: c.message};
        return {state: '', chip: '수집 꺼짐'};
    }
    function uploadSummary(u) {
        if (!u.enabled) return {state: '', chip: '전송 꺼짐 · 보관 ' + u.pending + '건'};
        if (u.pending > 0 && u.network?.state !== 'online') return {state: 'wait', chip: '전송 대기 ' + u.pending + '건'};
        if (u.pending > 0 && u.lastFailure > u.lastSuccess) return {state: 'bad', chip: '전송 실패 · 대기 ' + u.pending + '건'};
        if (u.pending > 0) return {state: 'wait', chip: '전송 중 · 대기 ' + u.pending + '건'};
        return {state: 'ok', chip: u.lastSuccess ? '전송 완료 · ' + ago(u.lastSuccess) : '전송할 기록 없음'};
    }

    window.refreshPanel = () => {
        if (sheet.hidden) return;
        const status = readStatus();
        const c = status.collection || {}, u = status.upload || {};
        const collect = collectionSummary(c), upload = uploadSummary(u), server = window.serverState || {};
        // 상태는 메인 화면에 표시하지 않고 설정 화면 안에서만 보여줍니다.
        if (!sheet.hidden) renderSheet(status, collect, upload, server);
    };

    function renderSheet(status, collect, upload, server) {
        const c = status.collection || {}, u = status.upload || {};
        // 수집
        setDot('sCollectDot', collect.state);
        byId('sCollectMessage').textContent = c.running ? c.message : (c.message || '수집하고 있지 않습니다.');
        byId('sCollectDetail').textContent = c.running
            ? (c.mode === 'route' ? '경로 안내 수집' : '자동 수집') + ' · ' + ago(c.startedAt) + ' 시작 · 감도 '
                + settings.rssiThreshold + ' dBm · 재저장 ' + settings.cooldownMinutes + '분'
            : (c.permissions ? '수집 시작을 누르거나 자동 수집을 켜세요.' : '블루투스·위치 권한이 필요합니다.');
        byId('startCollection').hidden = !!c.running;
        byId('stopCollection').hidden = !c.running;
        // 전송
        const net = u.network || {};
        setDot('sNetDot', !u.enabled ? '' : net.state === 'online' ? 'ok' : 'wait');
        byId('sNetwork').textContent = u.enabled ? (net.label || '-') : '전송 꺼짐 · ' + (net.label || '');
        byId('sPending').textContent = u.pending ?? 0;
        byId('sSent').textContent = u.sent ?? 0;
        byId('sFailed').textContent = u.failed ?? 0;
        byId('sLastSuccess').textContent = ago(u.lastSuccess);
        const error = byId('sLastError');
        error.hidden = !(u.lastError && u.lastFailure > u.lastSuccess);
        error.textContent = '최근 오류 (' + ago(u.lastFailure) + '): ' + u.lastError;
        const recent = byId('sRecent');
        recent.replaceChildren();
        for (const r of (u.recent || []).slice(0, 10)) {
            const item = el('li');
            const text = el('span', '', r.sensor + ' · ' + Number(r.temp).toFixed(1) + '℃ · CO2 ' + r.co2);
            text.append(el('small', 'muted', ' ' + ago(r.created) + (r.detail ? ' · ' + r.detail : '')));
            item.append(text, el('span', 'badge ' + r.state, STATE_LABEL[r.state] || r.state));
            recent.append(item);
        }
        if (!recent.children.length) recent.append(el('li', 'muted', '아직 수집한 기록이 없습니다.'));
        // 주변 신호
        const nearby = byId('sNearby');
        nearby.replaceChildren();
        for (const n of status.nearby || []) {
            const item = el('li');
            const text = el('span', '', (n.name || n.mac) + ' → ' + (n.sensor || '미등록'));
            text.append(el('small', 'muted', ' ' + n.rssi + ' dBm' + (n.temp === null ? ' · 데이터 형식 불일치' : ' · '
                + Number(n.temp).toFixed(1) + '℃') + ' · ' + ago(n.time)));
            // 형식을 못 읽으면 받은 원본 바이트를 보여줍니다(형식 확인용).
            if (n.temp === null && n.raw) {
                const raw = el('small', 'muted', n.raw);
                raw.style.cssText = 'display:block;font-family:monospace;word-break:break-all';
                text.append(raw);
            }
            item.append(text);
            if (!n.sensor) {
                const map = el('button', '', '번호 지정');
                map.onclick = () => { byId('aliasName').value = n.name || ''; byId('aliasSensor').focus(); };
                item.append(map);
            } else {
                const label = n.temp === null ? '형식 불일치'
                    : n.rssi >= settings.rssiThreshold ? '수집 범위' : '신호 약함';
                item.append(el('span', 'badge ' + (label === '수집 범위' ? 'sent' : 'retry'), label));
            }
            nearby.append(item);
        }
        if (!nearby.children.length) {
            nearby.append(el('li', 'muted', c.running ? '감지된 센서 신호가 없습니다. 센서 가까이 이동해 보세요.'
                : '수집 중일 때 표시됩니다.'));
        }
        // 서버·기기 정보
        setDot('sServerDot', server.state === 'ok' ? 'ok' : server.state === 'bad' ? 'bad' : 'wait');
        byId('sServer').textContent = server.text || '서버 확인 중';
        byId('sEndpoint').textContent = u.endpoint || '';
        byId('sSender').textContent = u.sender || '';
        byId('sVersion').textContent = status.version || '';
    }

    // ---- 설정 값 ----
    function renderSettings() {
        byId('optAuto').checked = !!settings.autoCollect;
        byId('optUpload').checked = !!settings.upload;
        for (const b of byId('optScan').children) b.classList.toggle('active', b.dataset.value === settings.scanMode);
        const rssi = byId('optRssi');
        [rssi.min, rssi.max] = settings.rssiRange || [-95, -50];
        rssi.value = settings.rssiThreshold;
        byId('optRssiValue').textContent = settings.rssiThreshold + ' dBm';
        byId('optCooldown').value = String(settings.cooldownMinutes);
        const list = byId('aliasList');
        list.replaceChildren();
        for (const [name, sensor] of Object.entries(settings.aliases || {})) {
            const item = el('li', '', name + ' → ' + sensor);
            const remove = el('button', '', '삭제');
            remove.onclick = () => {
                const aliases = {...settings.aliases};
                delete aliases[name];
                save({aliases}, '매핑을 삭제했습니다');
            };
            item.append(remove);
            list.append(item);
        }
        const all = settings.sensors || [];
        byId('sensorCount').textContent = all.length ? '인식 대상 ' + all.length + '개' : '';
        byId('sensorChips').replaceChildren(...all.map(sensor => el('span', 'badge', sensor.replace('sensor ', ''))));
    }
    function save(changes, message = '저장했습니다') {
        settings = parse(CampusSettings.save(JSON.stringify(changes)));
        renderSettings();
        toast(message);
        setTimeout(window.refreshPanel, 300);
    }

    byId('optAuto').onchange = e => save({autoCollect: e.target.checked},
        e.target.checked ? '자동 수집을 켰습니다' : '자동 수집을 껐습니다');
    byId('optUpload').onchange = e => save({upload: e.target.checked},
        e.target.checked ? '전송을 다시 시작합니다' : '전송을 멈추고 기기에 보관합니다');
    for (const b of byId('optScan').children) b.onclick = () => save({scanMode: b.dataset.value});
    byId('optRssi').oninput = e => { byId('optRssiValue').textContent = e.target.value + ' dBm'; };
    byId('optRssi').onchange = e => save({rssiThreshold: Number(e.target.value)});
    byId('optCooldown').onchange = e => save({cooldownMinutes: Number(e.target.value)});
    byId('aliasAdd').onclick = () => {
        const name = byId('aliasName').value.trim().toLowerCase();
        const number = Number(byId('aliasSensor').value);
        if (!name || !(number >= 1 && number <= 34)) { toast('BLE 이름과 1~34 센서 번호를 입력하세요'); return; }
        save({aliases: {...settings.aliases, [name]: 'sensor ' + String(number).padStart(2, '0')}}, '매핑을 추가했습니다');
        byId('aliasName').value = '';
        byId('aliasSensor').value = '';
    };
    byId('startCollection').onclick = () => {
        CampusSettings.startCollection();
        settings = parse(CampusSettings.load());
        renderSettings();
        setTimeout(window.refreshPanel, 500);
    };
    byId('stopCollection').onclick = () => { CampusSettings.stopCollection(); setTimeout(window.refreshPanel, 500); };
    byId('retryUploads').onclick = () => { CampusSettings.retryUploads(); toast('대기 중인 기록을 다시 보냅니다'); };

    // ---- 열기/닫기 ----
    function schedule() {
        clearInterval(pollTimer);
        if (!sheet.hidden) pollTimer = setInterval(window.refreshPanel, 2000);
    }
    function openSettings() {
        settings = parse(CampusSettings.load());
        renderSettings();
        if (typeof loadScenarios === 'function') loadScenarios();   // 서버의 가상 시나리오 목록을 열 때마다 새로 받습니다.
        sheet.hidden = false;
        byId('topPanel').setAttribute('aria-expanded', 'true');
        window.refreshPanel();
        schedule();
        byId('closeSettings').focus();
    }
    window.closeSettings = () => {
        if (sheet.hidden) return false;
        sheet.hidden = true;
        byId('topPanel').setAttribute('aria-expanded', 'false');
        byId('topPanel').focus();
        schedule();
        return true;
    };
    byId('topPanel').onclick = openSettings;
    byId('closeSettings').onclick = window.closeSettings;
    document.addEventListener('keydown', e => { if (e.key === 'Escape') window.closeSettings(); });

    settings = parse(CampusSettings.load());
    window.refreshPanel();
    schedule();
})();
