// ───────── 현재 기온·CO₂ 창 ─────────
// 경로 결과 시트 맨 아래 "지금 이 길의 기온 · CO₂" 막대를 누르거나 위로 밀면 열립니다.
//  · 위쪽: 선택한 경로의 평균 기온과 평균 CO₂(큰 숫자 + 쉬운 말 한마디)
//  · 가운데: 경로가 둘이면 경로별 값(누르면 그 경로를 선택)
//  · 아래쪽: 어떻게 계산했는지
// 기온은 서버가 보정한 구간 기온(센서 보정값 · 근처 센서 · 기상청, 시나리오면 가상 기온)을 구간 길이 비율로 평균합니다.
// CO₂는 서버가 경로 구간에 붙인 최근 5분 측정값을 쓰고, 없으면 경로 100m 안 센서의 최근 측정값(참고)을 씁니다.
(() => {
    const NEARBY_M = 100;
    const ROUTE_NAMES = {shortest: '최단 경로', comfortable: '쾌적 경로'};
    const peek = byId('climateOpen');
    const queryTime = new Intl.DateTimeFormat('ko-KR', {timeZone: 'Asia/Seoul', hour: 'numeric', minute: '2-digit'});
    let result = null, fetchedAt = null, latest = null, request = 0;
    const popup = BottomPopup.create('climate', {
        canOpen: () => Boolean(result) && !byId('routesPanel').hidden,
        onOpen: () => render()
    });

    // 서버 쾌적 기준과 같은 구간으로 기온을 쉬운 말로 바꿉니다.
    function temperatureFeel(t) {
        if (t === null) return ['정보 없음', 'none'];
        const {COLD_LIMIT, COOL, WARM, HOT_LIMIT} = routeMetrics.thresholds;
        if (t <= COLD_LIMIT) return ['많이 추워요', 'bad'];
        if (t >= HOT_LIMIT) return ['많이 더워요', 'bad'];
        if (t < COOL) return ['쌀쌀해요', 'caution'];
        if (t > WARM) return ['조금 더워요', 'caution'];
        return ['걷기 좋아요', 'ok'];
    }
    function co2Feel(ppm) {
        if (ppm === null) return ['정보 없음', 'none'];
        if (ppm <= 700) return ['맑아요', 'ok'];
        if (ppm <= 1000) return ['보통이에요', 'ok'];
        if (ppm <= 2000) return ['조금 답답해요', 'caution'];
        return ['탁한 편이에요', 'bad'];
    }
    // 가상 eCO₂: 서버 벌점 기준(scenario_eco2_thresholds 1000 · 2000 ppm 이상)과 같은 경계로 나눕니다.
    function eco2Feel(ppm) {
        if (ppm === null) return ['정보 없음', 'none'];
        if (ppm >= 2000) return ['탁한 편이에요', 'bad'];
        if (ppm >= 1000) return ['조금 답답해요', 'caution'];
        return [ppm <= 700 ? '맑아요' : '보통이에요', 'ok'];
    }

    // 경로 구간에 CO₂가 없을 때: 경로 정점에서 100m 안, 최근 1시간 안에 측정한 센서의 최신값(eCO₂ 센서 제외)
    function nearbyCo2(route) {
        if (!latest || !window.L) return null;
        const points = route.geometry.coordinates.map(([lng, lat]) => L.latLng(lat, lng));
        const found = latest.filter(sensor => sensor.fresh && sensor.co2_type !== 'eCO2'
            && Number.isFinite(sensor.co2) && sensor.co2 >= 400 && sensor.co2 < 5000
            && points.some(point => point.distanceTo([sensor.latitude, sensor.longitude]) <= NEARBY_M));
        if (!found.length) return null;
        return {ppm: found.reduce((sum, sensor) => sum + sensor.co2, 0) / found.length, sensors: found.length};
    }
    // 가상 시나리오에 eco2_ppm 열이 있으면 서버가 구간마다 가상 eCO₂를 붙여 줍니다.
    const scenarioEco2 = () => result?.scenario?.gas_type === 'eCO2';
    function climateOf(route) {
        const s = routeMetrics.stats(route);
        let co2 = null, co2Source = 'none', co2Count = 0;
        if (result.scenario) {
            if (scenarioEco2() && s.eco2 !== null) { co2 = s.eco2; co2Source = 'scenario_eco2'; co2Count = s.eco2Segments; }
            else co2Source = 'scenario';
        }
        else if (s.co2 !== null) { co2 = s.co2; co2Source = 'route'; co2Count = s.co2Segments; }
        else {
            const near = nearbyCo2(route);
            if (near) { co2 = near.ppm; co2Source = 'nearby'; co2Count = near.sensors; }
        }
        return {route, stats: s, temp: s.avg, co2, co2Source, co2Count};
    }
    const selectedIndex = () => Math.min(Math.max(selectedRoute, 0), result.routes.length - 1);
    const fmtTemp = t => t === null ? '–' : t.toFixed(1);
    const fmtCo2 = ppm => ppm === null ? '–' : String(Math.round(ppm));
    function co2Short(c) {
        if (c.co2Source === 'scenario') return 'CO₂ 없음(시나리오)';
        if (c.co2Source === 'scenario_eco2') return 'eCO₂ ' + fmtCo2(c.co2) + ' ppm(가상)';
        return c.co2 === null ? 'CO₂ 측정 없음' : 'CO₂ ' + fmtCo2(c.co2) + ' ppm';
    }

    function updatePeek() {
        if (!result) return;
        const c = climateOf(result.routes[selectedIndex()]);
        byId('climatePeek').textContent = '평균 ' + fmtTemp(c.temp) + '℃ · ' + co2Short(c);
    }
    function tile(id, value, unit, [feel, level], note) {
        const box = byId(id);
        const number = box.querySelector('.value');
        number.textContent = value;
        if (value !== '–') {
            const small = document.createElement('small');
            small.textContent = unit;
            number.append(small);
        }
        const tag = box.querySelector('.feel');
        tag.textContent = feel;
        tag.className = 'feel ' + level;
        box.querySelector('.note').textContent = note;
    }
    function render() {
        if (!result) return;
        const index = selectedIndex();
        const all = result.routes.map(climateOf);
        const c = all[index];
        const scenario = result.scenario;
        const eco2 = scenarioEco2();
        byId('climateTitle').textContent = eco2 ? '이 길의 기온 · eCO₂ (가상)' : scenario ? '이 길의 기온 · CO₂ (가상)' : '지금 이 길의 기온 · CO₂';
        byId('climateCo2').querySelector('.label').textContent = eco2 ? '평균 eCO₂ (가상)' : '평균 CO₂';
        byId('climateSub').textContent = [ROUTE_NAMES[c.route.route_type] || '선택한 경로',
            scenario ? '가상 시나리오' : '실시간', fetchedAt ? queryTime.format(fetchedAt) + ' 조회' : ''].filter(Boolean).join(' · ');

        const s = c.stats;
        tile('climateTemp', fmtTemp(c.temp), '℃', temperatureFeel(c.temp),
            s.min === null ? '기온 정보가 없어요' : '구간별 ' + s.min.toFixed(1) + ' ~ ' + s.max.toFixed(1) + '℃');
        const co2Note = {
            route: '측정 ' + c.co2Count + '곳 · 최근 5분',
            nearby: '근처 센서 ' + c.co2Count + '개 (참고)',
            scenario: eco2 ? '이 경로에는 eCO₂ 값이 없어요' : '시나리오에는 CO₂ 값이 없어요',
            scenario_eco2: '시나리오 ' + c.co2Count + '구간 · 가상 값',
            none: '최근 측정값이 없어요'
        }[c.co2Source];
        tile('climateCo2', fmtCo2(c.co2), 'ppm', c.co2Source === 'scenario' ? ['해당 없음', 'none']
            : c.co2Source === 'scenario_eco2' ? eco2Feel(c.co2) : co2Feel(c.co2), co2Note);

        // 경로가 둘이면 경로별 값을 함께 보여 주고, 누르면 그 경로를 선택합니다.
        // 두 경로가 같은 길이면 한 줄로 충분하므로 경로별 값은 숨깁니다.
        const rows = byId('climateRoutes'), compare = all.length > 1 && !result.comparison?.same_route;
        rows.hidden = !compare;
        rows.replaceChildren(...(!compare ? [] : all.map((item, i) => {
            const row = document.createElement('button');
            row.type = 'button';
            row.className = 'climate-route';
            row.setAttribute('role', 'radio');
            row.setAttribute('aria-checked', String(i === index));
            row.style.setProperty('--route', ROUTE_COLORS[item.route.route_type] || '#2f6fe4');
            const swatch = document.createElement('span'); swatch.className = 'sw';
            const name = document.createElement('span'); name.className = 'name';
            name.textContent = ROUTE_NAMES[item.route.route_type] || '경로 ' + (i + 1);
            const values = document.createElement('span'); values.className = 'vals';
            values.textContent = fmtTemp(item.temp) + '℃ · ' + co2Short(item);
            row.append(swatch, name, values);
            row.onclick = () => selectRoute(i);   // 지도와 결과 카드도 함께 바뀝니다.
            return row;
        })));

        const facts = [];
        const sources = Object.entries(s.sources).sort((a, b) => b[1] - a[1])
            .map(([key, n]) => (routeMetrics.sourceNames[key] || key) + ' ' + n + '구간');
        facts.push('평균 기온: 경로 ' + s.segments + '구간의 기온을 구간 길이 비율로 평균했어요'
            + (sources.length ? ' (' + sources.join(' · ') + ')' : ''));
        if (scenario && eco2) {
            facts.push("가상 시나리오 '" + scenario.id + "'의 기온·eCO₂예요. 실제 측정값이 아니에요");
            facts.push('eCO₂: 시나리오 값(구간에 붙은 센서 → 반경 안 가장 가까운 센서 → 시나리오 기본값 순)을 구간 길이 비율로 평균했어요');
            if (result.route_mode !== 'temperature_co2') {
                facts.push("경로 기준 '" + (CRITERIA[result.route_mode] || result.route_mode) + "'에서는 가상 eCO₂를 경로 선택에 쓰지 않아요. '온도 + CO₂' 기준에서 반영돼요");
            }
        } else if (scenario) {
            facts.push("가상 시나리오 '" + scenario.id + "'의 기온이에요. 실제 측정값이 아니에요");
            facts.push('온도 전용 시나리오라(eCO₂ 값 없음) CO₂는 표시하지 않아요');
        } else if (c.co2Source === 'route') {
            facts.push('CO₂: 경로 위 센서의 최근 5분 측정값(CO₂ 센서, 400~5000 ppm)을 구간 길이 비율로 평균했어요');
        } else if (c.co2Source === 'nearby') {
            facts.push('CO₂: 경로 구간에는 최근 5분 측정이 없어, 경로 ' + NEARBY_M + 'm 안 센서 ' + c.co2Count
                + '개의 최근 1시간 안 최신값을 평균했어요 (참고용, eCO₂ 센서 제외)');
        } else {
            facts.push('CO₂: 경로 위와 경로 ' + NEARBY_M + 'm 안에서 최근 CO₂ 측정값을 찾지 못했어요');
        }
        if (result.route_mode !== 'temperature_co2' && !scenario) {
            facts.push("경로 기준 '" + (CRITERIA[result.route_mode] || result.route_mode) + "'에서는 CO₂를 경로 선택에 쓰지 않아요. 여기서는 참고로만 보여 줘요");
        }
        const {COOL, WARM} = routeMetrics.thresholds;
        facts.push('기온 표시: ' + COOL + '~' + WARM + '℃ 걷기 좋아요 · 그 밖은 쌀쌀해요/조금 더워요 · '
            + (eco2 ? 'eCO₂ 표시: 700 ppm 이하 맑아요, 1000 미만 보통, 1000 이상 조금 답답해요, 2000 이상 탁한 편'
                : 'CO₂ 표시: 700 ppm 이하 맑아요, 1000 이하 보통'));
        if (fetchedAt) facts.push('조회 시각 ' + readingTime.format(fetchedAt) + ' (KST) · 경로를 다시 비교하면 새 값으로 바뀌어요');
        byId('climateFacts').replaceChildren(...facts.map(text => {
            const li = document.createElement('li');
            li.textContent = text;
            return li;
        }));
    }

    // 실시간 결과면 센서 최신값을 한 번 더 받아 둡니다(경로 구간에 CO₂가 없을 때 참고값으로 씀).
    async function loadLatest() {
        const mine = ++request;
        try {
            const {data} = await api('sensors/latest');
            if (mine !== request || !result) return;
            latest = data.sensors;
            updatePeek();
            if (popup.isOpen) render();
        } catch { /* 참고값이 없으면 경로 구간 값만 씁니다. */ }
    }

    window.prepareClimate = data => {
        result = data;
        fetchedAt = new Date();
        latest = null;
        request++;
        try {
            updatePeek();
            peek.hidden = false;
            if (!data.scenario) loadLatest();
        } catch (error) {   // 표시하지 못해도 경로 결과는 그대로 씁니다.
            console.error(error);
            result = null;
            peek.hidden = true;
        }
    };
    window.resetClimate = () => {
        popup.close(false);
        result = null;
        latest = null;
        request++;
        peek.hidden = true;
    };
    // 결과 카드나 지도에서 다른 경로를 고르면 막대와 창의 값도 그 경로로 바꿉니다.
    window.onRouteSelected = () => {
        if (!result) return;
        updatePeek();
        if (popup.isOpen) render();
    };
})();
