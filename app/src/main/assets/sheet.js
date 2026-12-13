// ───────── 아래 시트 접기·펼치기 ─────────
// 손잡이(#sheetGrip)를 아래로 끌면 시트가 한 줄 요약으로 접혀 지도(경로)가 넓게 보이고,
// 손잡이·요약을 위로 끌거나 누르면 다시 펼칩니다. 시트 내용이 맨 위일 때 내용을 아래로 끌어도 접힙니다.
// 크기가 바뀌면 지도를 다시 맞추고, 경로 결과를 보는 중이면 경로 전체가 보이게 다시 맞춥니다.
(() => {
    const sheet = byId('sheet'), grip = byId('sheetGrip'), peek = byId('sheetPeek');
    const COLLAPSE_DRAG = 60, EXPAND_DRAG = 40;
    let drag = null, sizingTimer, frame;
    const isCollapsed = () => sheet.classList.contains('collapsed');

    // 접힌 시트의 한 줄 요약
    function updatePeek() {
        let text = '길찾기', color = 'var(--accent)';
        if (activePanel === 'routes' && routes[selectedRoute]) {
            const route = routes[selectedRoute];
            text = (route.route_type === 'comfortable' ? '쾌적' : '최단') + ' 경로 · '
                + formatTime(route.estimated_time_sec) + ' · ' + route.distance_m + 'm';
            color = ROUTE_COLORS[route.route_type] || color;
        } else if (activePanel === 'nav' && window.navigation) {
            text = '안내 중 · 남은 ' + byId('navRemainTime').textContent + ' '
                + byId('navRemainDist').textContent;
            color = ROUTE_COLORS[window.navigation.route.route_type] || color;
        } else if (selected.destination) {
            text = '도착 · ' + (places.destination || '선택한 위치');
        }
        byId('sheetPeekText').textContent = text;
        peek.style.setProperty('--peek', color);
    }
    window.updateSheetPeek = () => { if (isCollapsed()) updatePeek(); };

    // 지도 크기 다시 맞추기(끌기 중에는 한 프레임에 한 번만)
    function refreshMap(fit) {
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(() => {
            if (!map) return;
            map.invalidateSize({pan: false});
            if (!fit) return;
            if (activePanel === 'routes') fitRoutes();
            else if (window.navigation) followCamera(window.navigation);
        });
    }
    // 현재 높이에서 목표 상태로 부드럽게 옮깁니다.
    function settle(collapse, animate = true) {
        clearTimeout(sizingTimer);
        const from = sheet.getBoundingClientRect().height;
        sheet.classList.remove('sizing', 'dragging');
        sheet.style.height = '';
        sheet.classList.toggle('collapsed', collapse);
        if (collapse) updatePeek();
        grip.setAttribute('aria-expanded', String(!collapse));
        if (!animate) { refreshMap(true); return; }
        const to = sheet.getBoundingClientRect().height;   // 목표 상태의 자연스러운 높이
        sheet.style.height = from + 'px';
        void sheet.offsetHeight;
        sheet.classList.add('sizing');
        sheet.style.height = to + 'px';
        sizingTimer = setTimeout(() => {
            sheet.classList.remove('sizing');
            sheet.style.height = '';
            refreshMap(true);
        }, 300);
        refreshMap(false);
    }
    const expand = (animate = true) => { if (isCollapsed()) settle(false, animate); };
    window.expandSheet = expand;

    // 끌기: 손잡이·요약은 언제나, 펼친 시트의 내용은 맨 위에서 아래로 끌 때만
    function start(event, fromContent) {
        if (BottomPopup?.openPopup) return;
        clearTimeout(sizingTimer);
        sheet.classList.remove('sizing');
        drag = {y0: event.touches[0].clientY, dy: 0, t0: Date.now(), h0: sheet.getBoundingClientRect().height,
            active: false, fromContent, wasCollapsed: isCollapsed()};
    }
    function move(event) {
        if (!drag) return;
        const y = event.touches[0].clientY, dy = y - drag.y0;
        if (!drag.active) {
            if (Math.abs(dy) < 6) return;
            // 내용에서 시작한 끌기는 맨 위에서 아래로 끌 때만(그 밖에는 평소처럼 스크롤)
            if (drag.fromContent && (dy < 0 || sheet.scrollTop > 0)) { drag = null; return; }
            drag.active = true;
            drag.y0 = y;
            if (drag.wasCollapsed && dy < 0) {   // 접힌 시트를 끌어 올리면 내용을 보이며 커집니다.
                sheet.classList.remove('collapsed');
                grip.setAttribute('aria-expanded', 'true');
            }
            sheet.classList.add('dragging');
            sheet.style.height = drag.h0 + 'px';
        }
        drag.dy = y - drag.y0;
        const max = window.innerHeight * .52;
        sheet.style.height = Math.max(56, Math.min(max, drag.h0 - drag.dy)) + 'px';
        refreshMap(false);
        if (event.cancelable) event.preventDefault();
    }
    function end() {
        if (!drag) return;
        const {dy, t0, active, wasCollapsed} = drag;
        drag = null;
        if (!active) return;
        const fast = Date.now() - t0 < 250;
        if (wasCollapsed) settle(!(dy < -EXPAND_DRAG || (fast && dy < -20)));
        else settle(dy > COLLAPSE_DRAG || (fast && dy > 30));
    }
    for (const el of [grip, peek]) el.addEventListener('touchstart', event => start(event, false), {passive: true});
    sheet.addEventListener('touchstart', event => {
        if (drag || isCollapsed() || event.target.closest('#sheetGrip, #sheetPeek')) return;
        if (sheet.scrollTop <= 0) start(event, true);
    }, {passive: true});
    sheet.addEventListener('touchmove', move, {passive: false});
    sheet.addEventListener('touchend', end);
    sheet.addEventListener('touchcancel', end);

    // 누르기·키보드: 손잡이는 접기/펼치기, 요약은 펼치기
    grip.onclick = () => settle(!isCollapsed());
    grip.onkeydown = event => {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); settle(!isCollapsed()); }
    };
    peek.onclick = () => expand();
})();
