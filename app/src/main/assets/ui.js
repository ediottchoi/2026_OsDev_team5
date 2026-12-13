const byId = id => document.getElementById(id);
const status = byId('status');
const base = byId('base');
const showSensors = byId('showSensors');
const defaultServer = 'https://dust-darkening-darling.ngrok-free.dev';
const readingTime = new Intl.DateTimeFormat('ko-KR', {
    timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
});
const ROUTE_COLORS = {shortest: '#2f6fe4', comfortable: '#0f8a5f'};
// 선택하지 않은 경로: 같은 색 계열에서 채도만 낮춘 색으로 그려 "다른 노선"임을 알 수 있게 합니다.
const DIMMED_COLORS = {shortest: '#9aabcf', comfortable: '#93b8a9'};
let map, sensorLayer, routeLayer, currentSensor, sensorRefresh, sensorRequest = 0, trendRequest = 0;
const selected = {}, pins = {}, activeBuildings = {}, places = {}, pending = new Map(), sensors = new Map();
let choosing = 'destination', nextId = 0, startLookup, lookupSequence = 0, pointRevision = 0;
let startMode = localStorage.getItem('startMode') === 'manual' ? 'manual' : 'gps';
let routes = [], routeDrawings = [], selectedRoute = 0;
let buildingLayer, myLocationLayer;
base.value = localStorage.getItem('server') || defaultServer;

// 서비스 범위: 캠퍼스 중심 반경 1km. 외부에서 캠퍼스로 들어오는 경로도 안내합니다. 서버도 같은 기준을 씁니다.
const CAMPUS_CENTER = [36.62816455, 127.4567312];
const SERVICE_RADIUS_M = 1000;
function inServiceArea(latlng) {
    return L.latLng(CAMPUS_CENTER).distanceTo(latlng) <= SERVICE_RADIUS_M;
}
function serviceCircle(points = 96) {
    const [lat, lng] = CAMPUS_CENTER, ky = 111320, kx = ky * Math.cos(lat * Math.PI / 180);
    return Array.from({length: points}, (_, i) => {
        const a = 2 * Math.PI * i / points;
        return [lat + SERVICE_RADIUS_M * Math.sin(a) / ky, lng + SERVICE_RADIUS_M * Math.cos(a) / kx];
    });
}

function api(path, body) {
    const id = ++nextId;
    return new Promise((resolve, reject) => {
        pending.set(id, {resolve, reject});
        CampusServer.request(id, base.value.trim().replace(/\/$/, ''), '/api/v1/' + path,
            body ? JSON.stringify(body) : '');
    });
}
window.receive = (id, raw) => {
    const request = pending.get(id);
    if (!request) return;
    pending.delete(id);
    try {
        const response = JSON.parse(raw);
        if (response.status !== 'OK') throw Error(response.message || '응답 오류');
        request.resolve(response);
    } catch (error) { request.reject(error); }
};

// ───────── 패널 전환: 경로 설정 ↔ 경로 결과 ─────────
let activePanel = 'planner';
const PANELS = {planner: 'planner', routes: 'routesPanel', nav: 'navPanel'};
function showPanel(name) {
    if (name === activePanel) return;
    window.expandSheet?.(false);   // 접어 둔 시트는 화면이 바뀔 때 펼칩니다.
    const show = byId(PANELS[name]);
    const hide = byId(PANELS[activePanel]);
    activePanel = name;
    const reveal = () => {
        hide.hidden = true;
        hide.classList.remove('out');
        show.classList.add('in');
        show.hidden = false;
        void show.offsetHeight;            // 시작 위치를 적용한 뒤 애니메이션
        show.classList.remove('in');
        byId('sheet').scrollTop = 0;
        byId('map').classList.toggle('routes-shown', name !== 'planner');   // 경로를 보는 동안 건물 번호를 흐리게
        setTimeout(() => { map?.invalidateSize(); if (name === 'routes') fitRoutes(); }, 280);
    };
    hide.classList.add('out');
    setTimeout(reveal, 220);
}

// ───────── 출발지: 내 위치(GPS) / 직접 선택 ─────────
function setStartMode(next, lookup = true) {
    startMode = next;
    localStorage.setItem('startMode', next);
    for (const b of byId('startMode').children) b.classList.toggle('active', b.dataset.mode === next);
    byId('startIcon').hidden = next !== 'gps';
    if (next === 'gps') {
        if (lookup) locate({start: true});
        else if (!selected.start) setStartLabel('내 위치', '눌러서 현재 위치 찾기');
        if (selected.start || !lookup) mode('destination');
    } else {
        cancelStartLookup();
        if (places.start === '내 위치') setStartLabel('내 위치', '지도나 건물 번호를 눌러 출발지를 바꿀 수 있어요');
        else if (!selected.start) setStartLabel('출발지를 지도나 건물 번호에서 선택', '', true);
        mode('start');
    }
}
function setStartLabel(text, hint, placeholder = false) {
    byId('startName').textContent = text;
    byId('startName').classList.toggle('placeholder', placeholder);
    byId('startHint').textContent = hint || '';
}
function mode(key) {
    if (key === 'start' && startMode === 'gps') key = 'destination';
    choosing = key;
    for (const name of ['start', 'destination']) byId(name).classList.toggle('active', name === key);
    if (selected.start && selected.destination) status.textContent = '';
    else status.textContent = '지도나 건물 번호를 눌러 ' + (key === 'start' ? '출발지' : '도착지') + '를 선택하세요.';
}
function selectPoint(key, latlng, place, building, accuracy) {
    pointRevision++;
    selected[key] = {latitude: latlng.lat, longitude: latlng.lng};
    places[key] = place || '지도에서 선택한 위치';
    if (pins[key]) pins[key].remove();
    activeBuildings[key]?.getElement()?.classList.remove('selected-' + key);
    activeBuildings[key] = building;
    const color = key === 'start' ? '#0f8a5f' : '#2f6fe4';
    if (building) {
        pins[key] = undefined;
        building.getElement()?.classList.add('selected-' + key);
    } else if (key === 'start' && place === '내 위치') {
        pins[key] = undefined;   // 내 위치 점(showMyLocation)이 출발지 표시를 겸합니다.
    } else if (key === 'destination') {
        // 도착지는 입력칸 아이콘처럼 네모로 그려 내 위치(파란 원)와 구분합니다.
        pins[key] = L.marker(latlng, {pane: 'pins', interactive: false, keyboard: false,
            icon: L.divIcon({className: 'dest-pin', iconSize: [18, 18]})}).addTo(map);
    } else {
        pins[key] = L.circleMarker(latlng, {radius: 8, color: '#fff', weight: 3, fillColor: color, fillOpacity: 1,
            pane: 'pins', interactive: false}).addTo(map);
    }
    if (key === 'start') setStartLabel(places.start, accuracy ? 'GPS · 오차 약 ' + accuracy + 'm' : '');
    else {
        byId('destinationName').textContent = places.destination;
        byId('destinationName').classList.remove('placeholder');
    }
    clearRoutes();
    if (key === 'start' && !selected.destination) mode('destination');
    else if (!selected.start) mode('start');
    else mode(choosing);
    byId('go').disabled = !(selected.start && selected.destination);
    window.updateSheetPeek?.();
}

// ───────── 현재 위치 찾기 ─────────
// purpose.start: 내 위치 모드에서 출발지로 설정 / purpose.center: 지도를 내 위치로 이동(◎ 버튼)
function cancelStartLookup() {
    if (!startLookup) return;
    clearTimeout(startLookup.timer);
    byId('start').classList.remove('locating');
    byId('gpsStart').classList.remove('locating');
    CampusBluetooth.cancelCurrentLocation();
    startLookup = undefined;
}
function locate(purpose) {
    cancelStartLookup();
    const id = ++lookupSequence;
    if (purpose.start) {
        byId('start').classList.add('locating');
        setStartLabel('내 위치', '현재 위치를 찾는 중…');
    }
    if (purpose.center) byId('gpsStart').classList.add('locating');
    startLookup = {id, ...purpose};
    armLocationTimer(id, 60000);
    CampusBluetooth.findCurrentLocation(id);
}
function beginStartLookup() { locate({start: true}); }
function notify(text) {
    if (window.showToast) window.showToast(text);
    else status.textContent = text;
}
function armLocationTimer(id, timeout) {
    clearTimeout(startLookup.timer);
    startLookup.timer = setTimeout(() => {
        if (startLookup?.id !== id) return;
        const purpose = startLookup;
        cancelStartLookup();
        if (purpose.start) setStartLabel('내 위치', '위치를 찾지 못했어요 · 눌러서 다시 시도하거나 직접 선택으로 바꾸세요');
        if (purpose.center) notify('현재 위치를 찾지 못했어요. 위치 권한과 GPS를 확인해 주세요.');
    }, timeout);
}
window.receiveLocationProgress = (id, message, searching) => {
    if (startLookup?.id !== id) return;
    if (startLookup.start) byId('startHint').textContent = message;
    if (searching) armLocationTimer(id, 31000);
};
function showMyLocation(latlng, accuracy) {
    myLocationLayer?.remove();
    const dot = L.marker(latlng, {pane: 'pins', interactive: false, keyboard: false,
        icon: L.divIcon({className: 'my-location', html: '<span class="halo"></span><span class="core"></span>', iconSize: [18, 18]})});
    const layers = [dot];
    if (accuracy) layers.unshift(L.circle(latlng, {radius: accuracy, stroke: false, fillColor: '#2f6fe4',
        fillOpacity: .12, interactive: false, pane: 'pins'}));
    myLocationLayer = L.layerGroup(layers).addTo(map);
}
window.receiveCurrentLocation = (id, coordinates, message, accuracy) => {
    if (startLookup?.id !== id) return;
    const purpose = startLookup;
    cancelStartLookup();
    if (!coordinates) {
        if (purpose.start) setStartLabel('내 위치', message);
        if (purpose.center) notify(message || '현재 위치를 가져올 수 없습니다.');
        return;
    }
    const here = L.latLng(coordinates);
    const inside = inServiceArea(here);
    showMyLocation(here, accuracy);
    // 경로를 보고 있거나 계산 중일 때 늦게 도착한 위치로 출발지를 바꾸면 경로가 사라지므로, 점만 갱신합니다.
    if (activePanel !== 'planner' || byId('go').dataset.busy) purpose.start = false;
    if (purpose.start) {
        if (inside) selectPoint('start', here, '내 위치', undefined, accuracy);
        else setStartLabel('내 위치', '현재 위치가 캠퍼스 반경 1km 밖이에요 · 직접 선택으로 출발지를 고르세요');
    }
    if (purpose.center || (purpose.start && inside && !selected.destination)) {
        if (inside) map.setView(here, Math.max(17, map.getZoom()));
        else notify('현재 위치가 캠퍼스 반경 1km 밖이라 지도를 옮길 수 없어요.');
    }
};

// ───────── 경로 결과: 선택한 경로는 진하게, 다른 경로는 채도를 낮춰 흐리게 ─────────
function clearRoutes() {
    routes = [];
    routeDrawings = [];
    routeLayer?.clearLayers();
    byId('results').replaceChildren();
    byId('routeNote').replaceChildren();
    window.resetExplain?.();
    window.resetClimate?.();
}
function formatTime(seconds) {
    const m = Math.floor(seconds / 60), s = seconds % 60;
    return m ? m + '분' + (s ? ' ' + s + '초' : '') : s + '초';
}
function drawRoutes() {
    routeLayer.clearLayers();
    routeDrawings = routes.map((route, index) => {
        const latlngs = route.geometry.coordinates.map(([lng, lat]) => [lat, lng]);
        const casing = L.polyline(latlngs, {color: '#fff', weight: 11, opacity: 0, interactive: false});
        const line = L.polyline(latlngs, {weight: 6, lineCap: 'round', lineJoin: 'round'});
        const hit = L.polyline(latlngs, {opacity: 0, weight: 22});   // 손가락으로 누르기 쉽게
        hit.on('click', event => { L.DomEvent.stop(event); selectRoute(index); });
        const tips = L.layerGroup(route.segments?.map((edge, i) => {
            if (edge.data_type !== 'estimated') return null;
            const [a, b] = latlngs.slice(i, i + 2);
            return b && L.polyline([a, b], {opacity: 0.01, weight: 14})
                .bindTooltip(edge.temperature === null ? '추정 근거 없음' : '추정 ' + edge.temperature.toFixed(1) + '℃');
        }).filter(Boolean) || []);
        const group = L.layerGroup([casing, line, hit]).addTo(routeLayer);
        return {group, casing, line, tips};
    });
}
function selectRoute(index) {
    selectedRoute = index;
    routeDrawings.forEach((d, i) => {
        const active = i === index;
        const color = ROUTE_COLORS[routes[i].route_type] || '#2f6fe4';
        d.casing.setStyle(active ? {opacity: 1, weight: 11} : {opacity: .9, weight: 9});
        d.line.setStyle(active ? {color, opacity: 1, weight: 7}
            : {color: DIMMED_COLORS[routes[i].route_type] || '#a9b3af', opacity: .95, weight: 5});
        if (active) { d.tips.addTo(routeLayer); }
        else d.tips.remove();
    });
    routeDrawings[index]?.group.eachLayer(layer => layer.bringToFront?.());
    for (const card of byId('results').children) card.setAttribute('aria-checked', String(Number(card.dataset.index) === index));
    window.onRouteSelected?.(index);   // 현재 기온·CO₂ 막대도 고른 경로 값으로
    window.updateSheetPeek?.();
}
function fitRoutes() {
    if (!routeDrawings.length) return;
    const bounds = L.featureGroup(routeDrawings.map(d => d.line)).getBounds();
    map.fitBounds(bounds, {paddingTopLeft: [56, 180], paddingBottomRight: [56, 72], maxZoom: 17});
}
const CRITERIA = {shortest: '최단', temperature: '온도', temperature_co2: '온도 + CO₂'};
// 경로 결과 위에는 경로 기준(온도 / 온도 + CO₂)과 데이터 종류(실시간 / 가상 시나리오)만 보여 줍니다.
// 왜 이 경로인지(시간·거리 차이, 시나리오 제한, 그늘 제외 등)는 추천 이유 창(explain.js)에서 설명합니다.
function renderRouteChips(data) {
    const chip = (text, kind) => {
        const span = document.createElement('span');
        span.className = 'chip ' + kind;
        span.textContent = text;
        return span;
    };
    byId('routeNote').replaceChildren(
        chip(CRITERIA[data.route_mode] || data.route_mode, 'criterion'),
        data.scenario ? chip('가상 시나리오', 'scenario') : chip('실시간', 'live'));
}
function renderRouteOptions(data, message) {
    const results = byId('results');
    results.replaceChildren();
    routes.forEach((route, index) => {
        const comfort = route.route_type === 'comfortable';
        const estimated = route.segments?.filter(e => e.data_type === 'estimated').length || 0;
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'route-option';
        card.dataset.index = index;
        card.setAttribute('role', 'radio');
        card.style.setProperty('--route', ROUTE_COLORS[route.route_type] || '#2f6fe4');
        const swatch = document.createElement('span'); swatch.className = 'swatch';
        const body = document.createElement('span'); body.className = 'body';
        const time = document.createElement('span'); time.className = 'time'; time.textContent = formatTime(route.estimated_time_sec);
        const meta = document.createElement('span'); meta.className = 'meta';
        meta.textContent = route.distance_m + 'm · 센서 ' + (route.sensor_ids?.length || 0) + '개 · 추정 ' + estimated + '구간'
            + (comfort && data.comparison?.same_route ? ' · 최단과 같은 길' : '');
        body.append(time, document.createElement('br'), meta);
        const tag = document.createElement('span'); tag.className = 'tag'; tag.textContent = comfort ? '쾌적' : '최단';
        card.append(swatch, body, tag);
        card.onclick = () => selectRoute(index);
        results.append(card);
    });
    renderRouteChips(data);
    window.prepareExplain?.(data, message);
    window.prepareClimate?.(data);
    // 가상 시나리오로 비교한 경로도 같은 길이므로 안내를 시작할 수 있습니다.
    byId('startGuide').hidden = false;
    byId('startGuide').disabled = !routes.length;
}
// 온도 기준에서는 최단·쾌적 경로를 항상 둘 다 보여 줍니다.
// 이전 서버는 쾌적 경로가 최단과 같으면 최단 하나만 보내므로, 그때는 같은 경로를 쾌적 경로로도 보여 줍니다.
// (쾌적 경로가 너무 오래 걸려 빠진 경우는 이전 서버가 경로를 보내지 않아 앱에서 만들 수 없습니다.)
function withBothRoutes(data, message) {
    if (data.route_mode === 'shortest' || data.routes.length !== 1 || /허용 범위/.test(message || '')) return data;
    const [first] = data.routes;
    const comfortable = {...first, route_id: first.route_id + '-comfortable', route_type: 'comfortable', route_mode: data.route_mode};
    return {...data, routes: [first, comfortable], comparison: {additional_time_sec: 0, additional_distance_m: 0,
        avoided_uncomfortable_segments: 0, avoided_segment_ids: [], same_route: true, within_time_limit: true,
        recommended: 'comfortable'}};
}
// 먼저 보여 줄 경로: 서버가 알려 준 추천 경로, 없으면 쾌적 경로, 없으면 첫 경로
function recommendedIndex(data) {
    const type = data.comparison?.recommended || 'comfortable';
    const index = data.routes.findIndex(r => r.route_type === type);
    return index >= 0 ? index : Math.max(0, data.routes.findIndex(r => r.route_type === 'comfortable'));
}
// 설정의 '건물 그늘 반영'을 끄면 서버에 그늘을 무시하도록(shade_factor 1) 요청합니다.
function shadeEnabled() { return localStorage.getItem('useShade') !== '0'; }
function withShadeOption(payload) {
    if (!shadeEnabled()) payload.shade_factor = 1;
    return payload;
}
async function compare() {
    const go = byId('go');
    const revision = pointRevision;
    go.disabled = true;
    go.dataset.busy = '1';
    status.textContent = '경로를 계산하는 중입니다.';
    try {
        const scenarioId = byId('scenarioMode').value;
        const payload = {...selected, route_mode: byId('routeMode').value};
        if (scenarioId) payload.scenario_id = scenarioId;
        withShadeOption(payload);
        const response = await api('routes/recommend', payload);
        if (revision !== pointRevision) return;
        const message = response.message, data = withBothRoutes(response.data, message);
        routes = data.routes;
        drawRoutes();
        renderRouteOptions(data, message);
        // 추천 경로를 먼저 보여 주고, 다른 경로는 흐리게 둡니다.
        selectRoute(recommendedIndex(data));
        byId('tripStart').textContent = places.start;
        byId('tripEnd').textContent = places.destination;
        status.textContent = '';
        showPanel('routes');
    } catch (error) { if (revision === pointRevision) status.textContent = error.message; }
    finally { go.disabled = !(selected.start && selected.destination); delete go.dataset.busy; }
}
byId('routeMode').onchange = () => {
    pointRevision++;
    clearRoutes();
    if (selected.start && selected.destination) status.textContent = '경로 비교를 눌러 주세요.';
};

function editTrip() {
    showPanel('planner');
    mode(selected.destination ? 'destination' : choosing);
}

// ───────── 안내 시작: 길 안내(nav.js)를 시작하고, 센서 수집은 뒤에서 함께 시작합니다 ─────────
byId('startGuide').onclick = () => { if (routes[selectedRoute]) startNavigation(routes[selectedRoute]); };

// 수집 상태는 설정 화면(settings.js)이 표시합니다.
window.receiveCollectionStatus = (active, message) => {
    window.collectionState = {active, message};
    window.onCollectionMessage?.(active, message);
    window.refreshPanel?.();
};
window.serverState = {state: 'unknown', text: '서버 확인 중'};
function setServerState(state, text) {
    window.serverState = {state, text, time: Date.now()};
    window.refreshPanel?.();
}

function setup() {
    for (const b of byId('startMode').children) b.onclick = () => setStartMode(b.dataset.mode);
    byId('editTrip').onclick = editTrip;
    byId('editTripButton').onclick = editTrip;
    if (!window.L) {
        status.textContent = '지도 라이브러리를 불러오려면 인터넷 연결이 필요합니다.';
        if (base.value) connect(false);
        return;
    }
    map = L.map('map', {zoomControl: false, zoomSnap: .25}).setView([36.629, 127.455], 16);   // 모바일 지도처럼 핀치 줌 사용
    map.createPane('pins').style.zIndex = 650;   // 출발·도착·내 위치 표시는 건물 번호(600)보다 위에
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);
    // 선택 가능 범위(반경 1km) 밖은 어둡게, 범위는 점선 원으로, 캠퍼스 경계는 초록 선으로 표시합니다.
    const circle = serviceCircle();
    L.polygon([[[90, -180], [90, 180], [-90, 180], [-90, -180]], circle],
        {stroke: false, fillColor: '#1f2a27', fillOpacity: .16, interactive: false}).addTo(map);
    L.polygon(circle, {color: '#2f6fe4', weight: 2.5, opacity: .7, dashArray: '8 8', fill: false, interactive: false}).addTo(map);
    L.polygon(campusBoundary, {color: '#0f8a5f', weight: 3, opacity: .85, fill: false, interactive: false}).addTo(map);
    map.setMaxBounds(L.latLng(CAMPUS_CENTER).toBounds(3200));
    map.setMinZoom(14);
    sensorLayer = L.layerGroup();
    routeLayer = L.layerGroup().addTo(map);
    buildingLayer = L.layerGroup();
    for (const [code, name, lat, lng, walkLat, walkLng] of campusBuildings) {
        const label = code + ' ' + name;
        const width = 14 + code.length * 6;
        const number = L.divIcon({className: 'building-number', html: code, iconSize: [width, 22]});
        const marker = L.marker([lat, lng], {icon: number, title: label, alt: label, bubblingMouseEvents: false})
            .addTo(buildingLayer);
        marker.on('add', () => {   // 건물 번호를 다시 켤 때 접근성 이름과 선택 표시를 되살립니다.
            marker.getElement()?.setAttribute('aria-label', label);
            for (const key of ['start', 'destination']) {
                if (activeBuildings[key] === marker) marker.getElement()?.classList.add('selected-' + key);
            }
        });
        const tooltip = document.createElement('span');
        tooltip.textContent = label;
        marker.bindTooltip(tooltip).on('click', () => {
            if (activePanel !== 'planner') return;   // 경로를 보는 중에는 지점을 바꾸지 않습니다.
            if (choosing === 'start') cancelStartLookup();
            selectPoint(choosing, L.latLng(walkLat, walkLng), label, marker);
        });
    }
    map.on('click', ({latlng}) => {
        if (activePanel !== 'planner') return;
        if (!inServiceArea(latlng)) {
            status.textContent = '캠퍼스 반경 1km 밖은 경로 안내 대상이 아닙니다. 점선 원 안에서 선택해 주세요.';
            return;
        }
        if (choosing === 'start') cancelStartLookup();
        selectPoint(choosing, latlng);
    });
    byId('start').onclick = () => startMode === 'gps' ? beginStartLookup() : mode('start');
    byId('destination').onclick = () => mode('destination');
    // 지도 위 내 위치 버튼: 내 위치(GPS) 모드로 바꾸고 현재 위치를 출발지로 잡습니다.
    // ◎ 내 위치로 이동: 지도를 현재 위치로 옮기고, 내 위치 모드로 경로를 고르는 중이면 출발지도 갱신합니다.
    byId('gpsStart').onclick = () => {
        if (window.navigation) return recenterNavigation();   // 안내 중: 내 위치를 다시 따라가기
        locate({center: true, start: startMode === 'gps' && activePanel === 'planner'});
    };
    // 건물 번호 표시(지도 위 토글)와 센서 표시(설정 화면)는 선택을 기억합니다.
    const showBuildings = byId('showBuildings');
    showBuildings.checked = localStorage.getItem('showBuildings') !== '0';
    if (showBuildings.checked) buildingLayer.addTo(map);
    showBuildings.onchange = () => {
        localStorage.setItem('showBuildings', showBuildings.checked ? '1' : '0');
        if (showBuildings.checked) buildingLayer.addTo(map); else buildingLayer.remove();
    };
    showSensors.onchange = () => {
        localStorage.setItem('showSensors', showSensors.checked ? '1' : '0');
        if (showSensors.checked) {
            sensorLayer.addTo(map);
            connect(false);
            sensorRefresh = setInterval(() => connect(false), 60000);
        } else {
            clearInterval(sensorRefresh);
            sensorLayer.remove();
            currentSensor = undefined;
            byId('trends').hidden = true;
        }
    };
    // 건물 그늘 반영(설정 화면)도 선택을 기억합니다. 바꾸면 이전 결과는 닫고 다시 비교하게 합니다.
    const useShade = byId('useShade');
    useShade.checked = shadeEnabled();
    useShade.onchange = () => {
        localStorage.setItem('useShade', useShade.checked ? '1' : '0');
        pointRevision++;
        if (activePanel === 'routes') {
            clearRoutes();
            editTrip();
        }
        if (selected.start && selected.destination) status.textContent = '경로 비교를 눌러 주세요.';
        notify(useShade.checked ? '건물 그늘을 경로에 반영합니다' : '건물 그늘을 반영하지 않습니다');
    };
    // 앱을 열면: 내 위치 모드이고 위치 권한이 이미 있으면 바로 현재 위치를 출발지로 잡습니다.
    const canLocate = !CampusBluetooth.hasLocationPermission || CampusBluetooth.hasLocationPermission();
    setStartMode(startMode, startMode === 'gps' && canLocate);
    if (localStorage.getItem('showSensors') === '1') {
        showSensors.checked = true;
        showSensors.onchange();
    }
    if (base.value) connect();
}
function measurementText(sensor) {
    if (!Number.isFinite(sensor.temperature)) return '기온 측정값 없음';
    const time = Date.parse(sensor.measured_at);
    const kind = sensor.fresh ? '최근 측정' : '마지막 측정';
    return kind + ' ' + sensor.temperature.toFixed(1) + '℃'
        + (Number.isFinite(time) ? ' · ' + readingTime.format(time) + ' (KST)' : '');
}
// ───────── 시연용 가상 시나리오: 선택은 설정 화면(시연용 온도·eCO2 데이터)에서만 합니다 ─────────
let demoRoute = null;
async function loadScenarios() {
    const select = byId('scenarioMode'), hint = byId('scenarioHint');
    const address = base.value;
    try {
        const {data} = await api('scenarios');
        if (address !== base.value) return;
        demoRoute = data.demo_route || null;
        byId('applyDemoRoute').hidden = !demoRoute;
        const previous = select.value;
        select.replaceChildren(new Option('실시간',''),
            ...data.scenarios.map(name => new Option('가상 · ' + name,name)));
        select.value = data.scenarios.includes(previous) ? previous : '';
        select.disabled = data.scenarios.length === 0;
        hint.textContent = data.scenarios.length
            ? '가상 시나리오 ' + data.scenarios.length + '개 · 고르면 실측 대신 가상 기온·eCO2로 경로를 비교합니다'
            : '서버에 등록된 가상 시나리오가 없습니다';
        if (select.value !== previous) scenarioChanged(false);
    } catch (error) {
        if (address !== base.value) return;
        demoRoute = null;
        byId('applyDemoRoute').hidden = true;
        const active = select.value;
        select.replaceChildren(new Option('실시간',''));
        select.disabled = true;
        hint.textContent = error.message.includes('CSV') ? error.message : '시나리오 목록을 불러오지 못했습니다 · 실시간 기온을 씁니다';
        if (active) scenarioChanged(false);
    }
}
// 온도 데이터가 바뀌면 이전 데이터로 계산한 경로는 닫고 다시 비교하게 합니다.
function scenarioChanged(announce = true) {
    pointRevision++;
    const name = byId('scenarioMode').value;
    if (activePanel === 'routes') {
        clearRoutes();
        editTrip();
    }
    if (selected.start && selected.destination) status.textContent = '경로 비교를 눌러 주세요.';
    if (announce) notify(name ? '가상 시나리오 · ' + name : '실시간 기온으로 비교합니다');
}
byId('scenarioMode').onchange = () => scenarioChanged();
// 서버 설정(demo_route)에 데모 출발·도착지가 있으면, 버튼 하나로 위치와 온도+CO₂ 모드를 맞춥니다.
byId('applyDemoRoute').onclick = () => {
    if (!demoRoute || !map) return;
    setStartMode('manual', false);
    for (const key of ['start', 'destination']) {
        const p = demoRoute[key];
        selectPoint(key, L.latLng(p.latitude, p.longitude), key === 'start' ? '데모 출발지' : '데모 도착지');
    }
    byId('routeMode').value = 'temperature_co2';
    if (!byId('scenarioMode').value) byId('scenarioMode').selectedIndex = 1;
    scenarioChanged(false);
    window.closeSettings?.();
    editTrip();
    map.fitBounds([pins.start.getLatLng(), pins.destination.getLatLng()], {padding:[45,45]});
    notify('데모 위치와 온도+CO₂ 모드를 적용했습니다. 경로 비교를 눌러 주세요.');
};

async function connect(announce = true) {
    if (!base.value.trim()) { setServerState('bad', '서버 주소 없음'); return; }
    if (announce) loadScenarios();
    const request = ++sensorRequest;
    try {
        const {data} = await api('sensors/latest');
        if (request !== sensorRequest) return;
        localStorage.setItem('server', base.value.trim());
        setServerState('ok', '서버 연결됨 · 센서 ' + data.sensors.length + '개');
        if (!map) return;
        sensorLayer.clearLayers();
        sensors.clear();
        for (const sensor of data.sensors) {
            if (!inServiceArea(L.latLng(sensor.latitude, sensor.longitude))) continue;   // 범위 밖 센서는 다루지 않습니다.
            sensors.set(sensor.sensor_id, sensor);
            const label = document.createElement('span');
            label.textContent = sensor.sensor_id + ' · ' + measurementText(sensor)
                + (sensor.status === 'maintenance' ? ' · 센서 점검중' : '');
            L.circleMarker([sensor.latitude, sensor.longitude], {radius: 7, color: '#fff', weight: 2,
                fillColor: sensor.status === 'maintenance' ? '#e8783a' : '#1e9e6a', fillOpacity: 1, bubblingMouseEvents: false})
                .bindTooltip(label).on('click', () => showTrend(sensor.sensor_id)).addTo(sensorLayer);
        }
        if (currentSensor && sensors.has(currentSensor)) {
            byId('sensorMeasurement').textContent = measurementText(sensors.get(currentSensor));
        }
    } catch (error) {
        if (request === sensorRequest) setServerState('bad', '서버 연결 안 됨');
        if (announce && request === sensorRequest) status.textContent = error.message;
    }
}
async function showTrend(sensor) {
    if (!showSensors.checked || !sensors.has(sensor)) return;
    const request = ++trendRequest;
    currentSensor = sensor;
    byId('trends').hidden = false;
    byId('sensorName').textContent = sensor;
    byId('sensorMeasurement').textContent = measurementText(sensors.get(sensor));
    const chart = byId('chart'), ctx = chart.getContext('2d');
    ctx.clearRect(0, 0, chart.width, chart.height);
    try {
        const {data} = await api('sensors/' + encodeURIComponent(sensor) + '/trend?day_type=' + byId('day').value);
        if (currentSensor !== sensor || request !== trendRequest) return;
        byId('trendStatus').textContent = data.valid ? '관측 ' + data.observed_days + '일' : '유효 관측이 5일 미만입니다.';
        const series = [['temperature_mean', '기온 (℃)', '#087f62'], ['co2_mean', data.co2_type + ' (ppm)', '#335dd9']];
        series.forEach(([key, label, color], index) => {
            const values = data.hours.filter(h => h[key] !== null);
            if (!values.length) return;
            const low = Math.min(...values.map(h => h[key])), high = Math.max(...values.map(h => h[key]));
            const y0 = index * 103;
            ctx.font = '14px sans-serif'; ctx.fillStyle = color;
            ctx.fillText(label + '  ' + low.toFixed(1) + ' ~ ' + high.toFixed(1), 8, y0 + 15);
            ctx.strokeStyle = color; ctx.beginPath();
            values.forEach((h, i) => {
                const x = 18 + 22 * h.hour, y = y0 + 85 - 55 * (h[key] - low) / (high - low || 1);
                i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
            });
            ctx.stroke(); ctx.fillText('0시', 8, y0 + 101); ctx.fillText('23시', 512, y0 + 101);
        });
    } catch (error) { if (currentSensor === sensor && request === trendRequest) byId('trendStatus').textContent = error.message; }
}
function setupCollection() {
    CampusBluetooth.status();
    CampusBluetooth.startAmbient();
}
byId('connect').onclick = () => connect();
byId('go').onclick = compare;
byId('day').onchange = () => showTrend(currentSensor);
setupCollection();
setup();


