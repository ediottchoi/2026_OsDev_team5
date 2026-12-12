// 길 안내: 실시간 위치를 경로 위 화살표로 보여 주고, 다음 회전을 안내하며, 경로를 벗어나면 현재 위치에서 다시 탐색합니다.
// 위치는 네이티브(MainActivity.startTracking)가 1초마다 receiveTrackedLocation(위도, 경도, 오차, 방향, 속도)으로 보냅니다.
const NAV = {
    SNAP_M: 25,               // 경로에서 이 거리 안이면 화살표를 경로 위에 붙입니다.
    OFF_ROUTE_M: 35,          // 이 거리(+ GPS 오차의 절반)를 넘으면 이탈 후보
    OFF_FIXES: 2,             // 이탈 후보가 연속 이 횟수면 재탐색(오차로 한 번 튄 위치는 무시)
    FAR_OFF_M: 80,            // 이만큼 멀어지면 바로 재탐색
    REROUTE_COOLDOWN_MS: 8000,
    ARRIVE_M: 15,
    TURN_DEG: 35,             // 이보다 크게 꺾이는 지점을 회전으로 안내
    FOLLOW_ZOOM: 17.5,
};
const clockFormat = new Intl.DateTimeFormat('ko-KR', {timeZone: 'Asia/Seoul', hour: '2-digit', minute: '2-digit'});
window.navigation = null;

function bearingOf(a, b) {   // 0 = 북쪽, 시계 방향(도)
    const y = (b.lng - a.lng) * Math.cos(a.lat * Math.PI / 180), x = b.lat - a.lat;
    return (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
}
function turnDelta(from, to) { return ((to - from + 540) % 360) - 180; }   // +: 오른쪽, -: 왼쪽
function formatDistance(m) {
    if (m >= 1000) return (m / 1000).toFixed(1) + 'km';
    return Math.max(10, Math.round(m / 10) * 10) + 'm';
}

// ───────── 경로 기하: 누적 거리, 지점 보간, 회전 지점 ─────────
function buildTrack(route) {
    const pts = route.geometry.coordinates.map(([lng, lat]) => L.latLng(lat, lng));
    const cum = [0];
    for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + pts[i - 1].distanceTo(pts[i]));
    const total = cum[cum.length - 1] || 0;
    const pointAt = d => {
        if (d <= 0) return pts[0];
        if (d >= total) return pts[pts.length - 1];
        let i = 1;
        while (cum[i] < d) i++;
        const t = (d - cum[i - 1]) / ((cum[i] - cum[i - 1]) || 1);
        return L.latLng(pts[i - 1].lat + (pts[i].lat - pts[i - 1].lat) * t, pts[i - 1].lng + (pts[i].lng - pts[i - 1].lng) * t);
    };
    const turns = [];
    for (let i = 1; i < pts.length - 1; i++) {
        // 짧은 꺾임(보도 모서리 등)에 흔들리지 않도록 앞뒤 12m 지점으로 방향을 잽니다.
        const before = pointAt(cum[i] - 12), after = pointAt(cum[i] + 12);
        if (before.distanceTo(pts[i]) < 3 || after.distanceTo(pts[i]) < 3) continue;
        const delta = turnDelta(bearingOf(before, pts[i]), bearingOf(pts[i], after));
        if (Math.abs(delta) < NAV.TURN_DEG) continue;
        const last = turns[turns.length - 1];
        if (last && cum[i] - last.at < 12) {
            if (Math.abs(delta) > Math.abs(last.delta)) turns[turns.length - 1] = {at: cum[i], delta};
            continue;
        }
        turns.push({at: cum[i], delta});
    }
    return {route, pts, cum, total, pointAt, turns};
}

// 현재 위치를 경로에 투영합니다. 지난 진행 위치 근처를 우선해 되돌아가는 구간에 잘못 붙지 않게 합니다.
function projectOnTrack(track, here, previousAlong) {
    const ky = 111320, kx = ky * Math.cos(here.lat * Math.PI / 180);
    let best = null, nearby = null;
    for (let i = 1; i < track.pts.length; i++) {
        const a = track.pts[i - 1], b = track.pts[i];
        const ax = (a.lng - here.lng) * kx, ay = (a.lat - here.lat) * ky;
        const dx = (b.lng - a.lng) * kx, dy = (b.lat - a.lat) * ky;
        const t = Math.max(0, Math.min(1, -(ax * dx + ay * dy) / ((dx * dx + dy * dy) || 1)));
        const dist = Math.hypot(ax + t * dx, ay + t * dy);
        const along = track.cum[i - 1] + t * (track.cum[i] - track.cum[i - 1]);
        const candidate = {dist, along, heading: bearingOf(a, b),
            point: L.latLng(a.lat + (b.lat - a.lat) * t, a.lng + (b.lng - a.lng) * t)};
        if (!best || dist < best.dist) best = candidate;
        if (along >= previousAlong - 30 && along <= previousAlong + 250 && (!nearby || dist < nearby.dist)) nearby = candidate;
    }
    return nearby && nearby.dist <= NAV.SNAP_M ? nearby : best;
}

function nextInstruction(nav) {
    const remain = Math.max(0, nav.track.total - nav.along);
    const turn = nav.track.turns.find(t => t.at > nav.along + 3 && t.at < nav.track.total - 8);
    if (!turn) return {icon: '↑', main: '목적지까지 ' + formatDistance(remain), sub: places.destination};
    const a = Math.abs(turn.delta), right = turn.delta > 0;
    const [icon, text] = a > 150 ? ['⤺', '유턴']
        : a < 60 ? [right ? '↗' : '↖', right ? '오른쪽 길로' : '왼쪽 길로']
        : [right ? '↱' : '↰', right ? '우회전' : '좌회전'];
    const d = turn.at - nav.along;
    return {icon, main: d < 15 ? '곧 ' + text : formatDistance(d) + ' 후 ' + text, sub: '도착지까지 ' + formatDistance(remain)};
}

// ───────── 화면 갱신 ─────────
function setBanner(icon, main, sub, tone = '') {
    const banner = byId('navBanner');
    banner.hidden = false;
    banner.className = 'nav-banner' + (tone ? ' ' + tone : '');
    byId('navIcon').textContent = icon;
    byId('navMain').textContent = main;
    byId('navSub').textContent = sub || '';
}
function updatePanel(nav) {
    const remain = Math.max(0, nav.track.total - nav.along);
    const seconds = nav.track.total ? Math.round(nav.route.estimated_time_sec * remain / nav.track.total) : 0;
    byId('navRemainTime').textContent = nav.arrived ? '도착' : Math.max(1, Math.round(seconds / 60)) + '분';
    byId('navRemainDist').textContent = nav.arrived ? '' : formatDistance(remain);
    byId('navArrive').textContent = nav.arrived ? '' : clockFormat.format(Date.now() + seconds * 1000) + ' 도착 예정';
}
function arrowIcon() {
    return L.divIcon({className: 'nav-arrow', iconSize: [34, 34], html:
        '<svg viewBox="0 0 34 34"><circle cx="17" cy="17" r="15" fill="#fff"/>'
        + '<path d="M17 6 L26.5 26 L17 21 L7.5 26 Z" fill="#2f6fe4" stroke="#1c4fb3" stroke-width="1"/></svg>'});
}
function drawProgress(nav, position, heading) {
    const split = Math.max(0, Math.min(nav.along, nav.track.total));
    const cut = nav.track.pointAt(split);
    let i = 1;
    while (i < nav.track.cum.length && nav.track.cum[i] <= split) i++;
    const passed = [...nav.track.pts.slice(0, i), cut], remaining = [cut, ...nav.track.pts.slice(i)];
    nav.passedLine.setLatLngs(passed);
    nav.casingLine.setLatLngs(remaining);
    nav.remainingLine.setLatLngs(remaining);
    nav.arrow.setLatLng(position);
    const svg = nav.arrow.getElement()?.querySelector('svg');
    if (svg) svg.style.transform = 'rotate(' + Math.round(heading) + 'deg)';
    nav.position = position;
}
function followCamera(nav) {
    if (!nav.following || !nav.position) return;
    const zoom = Math.max(map.getZoom(), NAV.FOLLOW_ZOOM);
    // 진행 방향 앞쪽이 더 보이도록 내 위치를 화면 아래쪽(높이의 18%)에 둡니다.
    const center = map.unproject(map.project(nav.position, zoom).subtract(L.point(0, map.getSize().y * 0.18)), zoom);
    map.setView(center, zoom, {animate: true, duration: .5});
}
function onUserDrag() {
    const nav = window.navigation;
    if (!nav) return;
    nav.following = false;   // 지도를 직접 움직이면 따라가기를 멈추고, ◎ 버튼으로 다시 따라갑니다.
    byId('gpsStart').classList.remove('following');
}
function recenterNavigation() {
    const nav = window.navigation;
    if (!nav) return;
    nav.following = true;
    byId('gpsStart').classList.add('following');
    followCamera(nav);
}

// ───────── 시작 / 위치 갱신 / 재탐색 / 도착 / 종료 ─────────
function startNavigation(route) {
    if (window.navigation) endNavigation(false);
    const color = ROUTE_COLORS[route.route_type] || '#2f6fe4';
    const nav = {route, track: buildTrack(route), along: 0, offCount: 0, lastReroute: 0, reroutes: 0,
        rerouting: false, following: true, arrived: false, lastFix: null};
    nav.layer = L.layerGroup().addTo(map);
    nav.passedLine = L.polyline([], {color: '#9aa5a1', weight: 6, opacity: .85, lineCap: 'round'}).addTo(nav.layer);
    nav.casingLine = L.polyline([], {color: '#fff', weight: 11, lineCap: 'round'}).addTo(nav.layer);
    nav.remainingLine = L.polyline([], {color, weight: 7, lineCap: 'round', lineJoin: 'round'}).addTo(nav.layer);
    nav.arrow = L.marker(nav.track.pts[0], {icon: arrowIcon(), pane: 'pins', interactive: false, keyboard: false}).addTo(nav.layer);
    window.navigation = nav;
    routeLayer.clearLayers();              // 다른 경로는 숨기고 안내 경로만 보여 줍니다.
    myLocationLayer?.remove();
    document.body.classList.add('navigating');
    byId('gpsStart').classList.add('following');
    byId('navNote').textContent = '';
    byId('endGuide').textContent = '안내 종료';
    map.on('dragstart', onUserDrag);
    showPanel('nav');
    drawProgress(nav, nav.track.pts[0], nav.track.pts[1] ? bearingOf(nav.track.pts[0], nav.track.pts[1]) : 0);
    updatePanel(nav);
    const first = nextInstruction(nav);
    setBanner(first.icon, first.main, '현재 위치를 확인하는 중…');
    setTimeout(() => { map.invalidateSize(); followCamera(nav); }, 520);
    CampusBluetooth.startTracking();
    CampusBluetooth.startRoute(JSON.stringify(route));   // 센서 수집(블루투스가 꺼져 있어도 안내는 계속됩니다)
}

window.receiveTrackedLocation = (lat, lng, accuracy, bearing, speed) => {
    const nav = window.navigation;
    if (!nav || nav.arrived) return;
    const here = L.latLng(lat, lng);
    const proj = projectOnTrack(nav.track, here, nav.along);
    const slack = Math.min(accuracy || 0, 40) / 2;
    const onRoute = proj.dist <= NAV.SNAP_M + slack;
    nav.offCount = proj.dist > NAV.OFF_ROUTE_M + slack ? nav.offCount + 1 : 0;
    if (onRoute) nav.along = proj.along;
    const heading = onRoute ? proj.heading
        : bearing >= 0 && speed > 0.5 ? bearing
        : nav.lastFix && nav.lastFix.distanceTo(here) > 2 ? bearingOf(nav.lastFix, here) : proj.heading;
    nav.lastFix = here;
    drawProgress(nav, onRoute ? proj.point : here, heading);
    updatePanel(nav);
    const destination = L.latLng(selected.destination.latitude, selected.destination.longitude);
    if ((onRoute && nav.track.total - nav.along <= NAV.ARRIVE_M) || here.distanceTo(destination) <= NAV.ARRIVE_M) {
        arrive(nav);
    } else if (nav.offCount >= NAV.OFF_FIXES || proj.dist > NAV.FAR_OFF_M + slack) {
        reroute(nav, here);
    } else if (!nav.rerouting) {
        const step = nextInstruction(nav);
        setBanner(step.icon, step.main, step.sub);
    }
    followCamera(nav);
};

window.receiveTrackingError = message => {
    if (!window.navigation) return;
    setBanner('!', '현재 위치를 받을 수 없어요', message, 'rerouting');
};

async function reroute(nav, here) {
    if (nav.rerouting || Date.now() - nav.lastReroute < NAV.REROUTE_COOLDOWN_MS) return;
    if (!inServiceArea(here)) {
        setBanner('!', '경로를 벗어났어요', '캠퍼스 반경 1km 안으로 돌아오면 다시 안내합니다', 'rerouting');
        return;
    }
    nav.rerouting = true;
    nav.lastReroute = Date.now();
    setBanner('⟳', '경로를 다시 찾는 중…', '현재 위치에서 새 경로를 계산합니다', 'rerouting');
    try {
        const start = {latitude: here.lat, longitude: here.lng};
        const routeMode = nav.route.route_mode || (nav.route.route_type === 'shortest' ? 'shortest' : 'temperature');
        const {data} = await api('routes/recommend', withShadeOption({start, destination: selected.destination, route_mode: routeMode}));
        if (window.navigation !== nav) return;
        const next = data.routes.find(r => r.route_type === nav.route.route_type) || data.routes[0];
        nav.route = next;
        nav.track = buildTrack(next);
        nav.along = 0;
        nav.offCount = 0;
        nav.reroutes++;
        routes = data.routes;
        selectedRoute = routes.indexOf(next);
        selected.start = start;              // 이후 "변경"·종료 화면에서도 새 출발지를 씁니다.
        places.start = '내 위치';
        byId('tripStart').textContent = places.start;
        byId('navNote').textContent = '경로를 벗어나 현재 위치에서 다시 안내합니다 (재탐색 ' + nav.reroutes + '회)';
        drawProgress(nav, here, nav.track.pts[1] ? bearingOf(nav.track.pts[0], nav.track.pts[1]) : 0);
        updatePanel(nav);
        const step = nextInstruction(nav);
        setBanner(step.icon, step.main, step.sub);
    } catch (error) {
        if (window.navigation === nav) setBanner('!', '경로를 다시 찾지 못했어요', error.message, 'rerouting');
    } finally {
        nav.rerouting = false;
    }
}

function arrive(nav) {
    nav.arrived = true;
    nav.along = nav.track.total;
    drawProgress(nav, nav.track.pts[nav.track.pts.length - 1], 0);
    updatePanel(nav);
    setBanner('●', '목적지에 도착했습니다', places.destination, 'arrived');
    byId('endGuide').textContent = '안내 마치기';
    CampusBluetooth.stopTracking();
    CampusBluetooth.endRoute();
}

function endNavigation(backToRoutes = true) {
    const nav = window.navigation;
    if (!nav) return;
    window.navigation = null;                // 이후 들어오는 위치·재탐색 결과는 모두 무시됩니다.
    // 화면부터 즉시 안내 전 상태로 되돌립니다(네이티브 호출이 실패해도 안내 화면이 남지 않도록).
    const banner = byId('navBanner');
    banner.hidden = true;
    banner.className = 'nav-banner';
    document.body.classList.remove('navigating');
    byId('gpsStart').classList.remove('following', 'locating');
    map.off('dragstart', onUserDrag);
    nav.layer.remove();
    try { CampusBluetooth.stopTracking(); } catch (error) { console.warn(error); }
    try { CampusBluetooth.endRoute(); } catch (error) { console.warn(error); }
    if (!backToRoutes) return;
    drawRoutes();                                   // 재탐색으로 바뀐 경로까지 반영해 경로 결과 화면으로 돌아갑니다.
    renderRouteOptions({comparison: null}, nav.reroutes ? '안내 중 경로를 다시 찾았습니다.' : '');
    selectRoute(Math.max(0, selectedRoute));
    showPanel('routes');
    notify('길 안내를 종료했습니다.');
}
byId('endGuide').onclick = () => endNavigation();

// 센서 수집 상태: 안내 중 수집을 시작하지 못하면(블루투스·권한) 짧게 알려 줍니다. 안내는 계속됩니다.
window.onCollectionMessage = (active, message) => {
    if (!window.navigation || !message) return;
    if (!active || /블루투스|권한|위치/.test(message)) notify('센서 수집: ' + message);
};

