// ───────── 추천 이유 창 ─────────
// 경로 결과(서버 응답)를 바탕으로 "왜 이 경로를 추천했는지"를 보여 줍니다.
//  · 위쪽: 숫자 없이 편하게 읽을 수 있는 설명
//  · 아래쪽(자세한 수치): 경로별 시간·거리·기온·그늘·CO₂ 비교표와 판단 근거
// 경로 결과 시트 맨 아래 막대를 누르거나 위로 밀어 올리면 열리고, 아래로 끌어내리거나 바깥을 누르면 닫힙니다.
(() => {
    // 서버 기본 쾌적 기준(comfort_thresholds [0, 5, 28, 33])과 같은 값입니다.
    const COLD_LIMIT = 0, COOL = 5, WARM = 28, HOT_LIMIT = 33;
    // 서버가 그늘·햇볕을 따지기 시작하는 기온(server/shade.py의 hot_start_c, cold_start_c 기본값)과 같은 값입니다.
    const SHADE_FROM = 20, SUN_BELOW = 15;
    const SENSOR_SOURCES = ['sensor_', 'neighbor_', 'scenario_sensor', 'scenario_neighbor'];
    const SOURCE_NAMES = {
        sensor_calibrated: '센서 실측', neighbor_calibrated: '근처 센서', asos: '기상청 기온',
        scenario_sensor: '시나리오 센서', scenario_neighbor: '시나리오 근처 센서',
        scenario_default: '시나리오 기본값', unavailable: '기온 없음'
    };
    // 가상 eCO₂ 벌점 기준: 서버 scenario_eco2_thresholds 기본값 [1000, 2000]과 같은 값입니다.
    const ECO2_CAUTION = 1000, ECO2_HIGH = 2000;
    const peek = byId('explainOpen');
    let current = null;
    const popup = BottomPopup.create('explain', {canOpen: () => Boolean(current) && !byId('routesPanel').hidden});

    // 가상 시나리오에 eco2_ppm 열이 있으면 서버가 구간마다 가상 eCO₂를 붙여 줍니다(scenario.gas_type === 'eCO2').
    const scenarioEco2 = data => data.scenario?.gas_type === 'eCO2';
    // 경로 선택에 공기 값을 썼는지: '온도 + CO₂' 기준일 때만. 실시간은 CO₂, 가상 시나리오는 eCO₂ 열이 있을 때만.
    const usesAir = data => data.route_mode === 'temperature_co2' && (!data.scenario || scenarioEco2(data));
    const airOf = (s, data) => data.scenario ? s.eco2 : s.co2;

    // ── 경로 한 개의 요약 수치 ──
    // 구간 길이는 응답에 없어서, 경로 거리를 구간별 보행 시간 비율로 나눠 어림합니다.
    function routeStats(route) {
        const segments = route.segments || [];
        const walk = segments.reduce((sum, s) => sum + (s.walking_time_sec || 0), 0) || 1;
        const s = {
            route, segments: segments.length, sensorSegments: 0, sources: {},
            count: {comfortable: 0, caution: 0, uncomfortable: 0}, length: {comfortable: 0, caution: 0, uncomfortable: 0},
            hotLength: 0, coldLength: 0, min: null, max: null, avg: null, co2: null, co2Segments: 0,
            eco2: null, eco2Segments: 0, eco2Max: null, badAirLength: 0,
            shade: route.shaded_distance_m || 0
        };
        let tempSum = 0, tempWeight = 0, co2Sum = 0, co2Weight = 0, eco2Sum = 0, eco2Weight = 0;
        for (const seg of segments) {
            const meters = route.distance_m * (seg.walking_time_sec || 0) / walk;
            const source = seg.temperature_source || 'unavailable';
            s.sources[source] = (s.sources[source] || 0) + 1;
            if (SENSOR_SOURCES.some(prefix => source.startsWith(prefix))) s.sensorSegments++;
            const t = seg.temperature;
            if (Number.isFinite(t)) {
                tempSum += t * meters;
                tempWeight += meters;
                s.min = s.min === null ? t : Math.min(s.min, t);
                s.max = s.max === null ? t : Math.max(s.max, t);
                if (t > SHADE_FROM) s.hotLength += meters;  // 서버가 그늘을 우선하기 시작하는 기준(20℃ 초과)
                if (t < SUN_BELOW) s.coldLength += meters;  // 햇볕을 우선하기 시작하는 기준(15℃ 미만)
            }
            if (seg.comfort_level in s.count) {
                s.count[seg.comfort_level]++;
                s.length[seg.comfort_level] += meters;
            }
            if (Number.isFinite(seg.co2_ppm)) {
                co2Sum += seg.co2_ppm * meters;
                co2Weight += meters;
                s.co2Segments++;
            }
            if (Number.isFinite(seg.eco2_ppm)) {   // 가상 시나리오의 eCO₂
                eco2Sum += seg.eco2_ppm * meters;
                eco2Weight += meters;
                s.eco2Segments++;
                s.eco2Max = s.eco2Max === null ? seg.eco2_ppm : Math.max(s.eco2Max, seg.eco2_ppm);
                if (seg.eco2_level === 'caution' || seg.eco2_level === 'uncomfortable') s.badAirLength += meters;
            }
        }
        if (tempWeight) s.avg = tempSum / tempWeight;
        if (co2Weight) s.co2 = co2Sum / co2Weight;
        if (eco2Weight) s.eco2 = eco2Sum / eco2Weight;
        s.shadeRatio = route.distance_m ? s.shade / route.distance_m : 0;
        s.uneasy = s.length.caution + s.length.uncomfortable;   // 주의·불쾌 구간을 걷는 거리
        return s;
    }
    // 지금 날씨가 더운 쪽인지, 추운 쪽인지(최단 경로 기준)
    function climateOf(s) {
        if (s.hotLength > 0 && s.hotLength >= s.coldLength) return 'hot';
        if (s.coldLength > 0) return 'cold';
        return 'mild';
    }

    // 최단 경로에서 비켜 간 불쾌 구간이 기온 때문인지, 가상 eCO₂ 때문인지
    // (온도 + CO₂ 기준의 가상 시나리오에서는 서버가 구간 등급을 기온·eCO₂ 중 나쁜 쪽으로 매깁니다)
    function avoidedKinds(S, data) {
        const ids = new Set(data.comparison?.avoided_segment_ids || []);
        const kinds = {temp: false, air: false};
        for (const seg of S.route.segments || []) {
            if (!ids.has(seg.segment_id)) continue;
            if (seg.eco2_level === 'uncomfortable') kinds.air = true;
            if (Number.isFinite(seg.temperature) && (seg.temperature <= COLD_LIMIT || seg.temperature >= HOT_LIMIT)) kinds.temp = true;
        }
        if (!kinds.temp && !kinds.air) kinds.temp = true;   // 구간 정보가 없으면 예전처럼 기온으로 봅니다.
        return kinds;
    }

    // ── 위쪽: 쉬운 설명 ──
    function comfortStory(S, C, data) {
        const c = data.comparison, t = c.additional_time_sec;
        const climate = climateOf(S);
        const withAir = usesAir(data);
        const reasons = [];
        if (c.avoided_uncomfortable_segments > 0) {
            const kinds = withAir && data.scenario ? avoidedKinds(S, data) : {temp: true, air: false};
            const hot = climate === 'cold' ? '많이 추운' : '많이 더운';
            reasons.push(['🚧', (kinds.temp && kinds.air ? hot + ' 곳과 공기가 탁한'
                : kinds.air ? '공기가 탁한' : hot) + ' 곳을 살짝 비켜 가요']);
        } else if (S.uneasy - C.uneasy >= 5) {
            reasons.push(['🙂', climate === 'cold' ? '추운 곳을 지나는 거리가 더 짧아요'
                : climate === 'hot' ? '더운 곳을 지나는 거리가 더 짧아요' : '걷기 불편한 곳을 덜 지나가요']);
        }
        if (S.avg !== null && C.avg !== null) {
            if (climate === 'hot' && S.avg - C.avg >= 0.2) reasons.push(['🌡️', '평균적으로 조금 더 시원한 길이에요']);
            if (climate === 'cold' && C.avg - S.avg >= 0.2) reasons.push(['🌡️', '평균적으로 조금 더 따뜻한 길이에요']);
        }
        if (shadeEnabled()) {
            if (climate === 'hot' && C.shadeRatio - S.shadeRatio >= 0.05) reasons.push(['🌳', '건물 그늘이 더 많아 햇볕을 덜 받아요']);
            if (climate === 'cold' && S.shadeRatio - C.shadeRatio >= 0.05) reasons.push(['☀️', '햇볕이 드는 길이 더 많아 덜 추워요']);
        }
        const airS = airOf(S, data), airC = airOf(C, data);
        if (withAir && data.scenario && S.badAirLength - C.badAirLength >= 5) {
            reasons.push(['🍃', '공기가 답답한 곳을 지나는 거리가 더 짧아요']);
        } else if (withAir && airS !== null && airC !== null && airS - airC >= 20) {
            reasons.push(['🍃', '공기가 더 맑은 쪽으로 지나가요']);
        }
        if (!reasons.length) {
            reasons.push(['🧭', withAir ? '길마다 기온·그늘·공기를 함께 따져 보니 이 길이 조금 더 편안했어요'
                : '길마다 기온과 그늘을 함께 따져 보니 이 길이 조금 더 편안했어요']);
        }
        const cost = t > 30 ? '대신 조금 더 걸어야 해요'
            : t > 0 ? '걷는 시간은 가장 빠른 길과 거의 같아요'
            : t === 0 ? '걷는 시간은 가장 빠른 길과 같아요' : '게다가 가장 빠른 길보다도 빨라요';
        reasons.push(['⏱️', cost, 'cost']);
        const title = t < 0 ? '더 쾌적하고, 더 빠르기까지 한 길이에요'
            : t === 0 ? '같은 시간에 더 쾌적한 길이에요'
            : t <= 30 ? '거의 같은 시간에 더 쾌적한 길이에요' : '조금 돌아가지만 더 쾌적한 길이에요';
        const lead = (climate === 'hot' ? '지금은 기온이 높은 편이라, 걷는 동안 덜 덥도록 길을 골라 봤어요.'
            : climate === 'cold' ? '지금은 쌀쌀한 편이라, 걷는 동안 덜 춥도록 길을 골라 봤어요.'
            : '걷는 동안 조금이라도 더 편안하도록 길을 골라 봤어요.')
            + (withAir ? (data.scenario ? ' 가상 시나리오의 공기(eCO₂) 값도 함께 살폈어요.' : ' 주변 공기 상태도 함께 살폈어요.') : '');
        return {badge: climate === 'hot' ? '🌳' : climate === 'cold' ? '☀️' : '🌿', title, lead, reasons};
    }
    // 쾌적 경로가 너무 오래 걸려 최단 경로를 먼저 보여 줄 때: 쾌적 경로의 좋은 점은 그대로 알려 줍니다.
    function detourStory(S, C, data) {
        const story = comfortStory(S, C, data);
        story.title = '쾌적한 길은 많이 돌아가요';
        story.lead = '더 쾌적한 길도 찾았지만 많이 돌아가야 해서, 가장 빠른 길을 먼저 보여 드려요. '
            + "쾌적 경로를 고르면 이런 점이 좋아요.";
        story.reasons = story.reasons.filter(([, , kind]) => kind !== 'cost');
        story.reasons.push(['⏱️', '대신 꽤 오래 더 걸어야 해요', 'cost']);
        return story;
    }
    function singleStory(S, data, message) {
        if (data.route_mode === 'shortest') {
            return {badge: '📏', title: '가장 빠른 길을 안내해요',
                lead: "경로 기준이 '최단'이라 기온은 따지지 않고 가장 짧은 길을 골랐어요.",
                reasons: [['📏', '목적지까지 가장 짧은 길이에요'],
                    ['💡', "더 쾌적한 길이 궁금하면 경로 기준을 '온도'로 바꿔 보세요"]]};
        }
        const climate = climateOf(S);
        const tooFar = /허용 범위/.test(message || '');
        let title = '지금은 가장 빠른 길이 가장 쾌적해요', lead;
        if (tooFar) {
            title = '가장 빠른 길로 안내해요';
            lead = '더 쾌적한 길도 찾아봤지만 너무 많이 돌아가야 해서, 빨리 도착하는 편이 더 낫다고 봤어요.';
        } else if (S.avg === null) {
            title = '가장 빠른 길로 안내해요';
            lead = '지금은 기온 정보를 받지 못해 길마다 쾌적함을 비교하기 어려웠어요.';
        } else if (!S.sensorSegments) {
            lead = '이 길 주변에는 센서가 없어 길마다 기온 차이가 드러나지 않았어요. 그래서 가장 빠른 길로 안내해요.';
        } else if (Object.values(S.count).filter(Boolean).length === 1) {
            lead = S.count.comfortable ? '가는 길 전체가 고르게 쾌적해서 굳이 돌아갈 필요가 없어요.'
                : '가는 길 전체의 기온이 비슷해서 돌아가도 크게 나아지지 않아요.';
        } else {
            lead = '주변 길을 두루 살펴봤지만 이보다 더 쾌적한 우회길은 없었어요.';
        }
        const reasons = [];
        if (climate === 'hot') {
            reasons.push(['🧢', S.count.uncomfortable ? '많이 더운 구간이 있어요. 물을 챙기고 그늘에서 쉬어 가세요'
                : '조금 더운 편이니 그늘 쪽으로 걸으면 좋아요']);
        } else if (climate === 'cold') {
            reasons.push(['🧣', S.count.uncomfortable ? '많이 추운 구간이 있어요. 따뜻하게 챙겨 입으세요'
                : '쌀쌀한 편이니 햇볕 드는 쪽으로 걸으면 좋아요']);
        } else if (S.avg !== null) {
            reasons.push(['🙂', '지금 기온은 걷기 좋은 편이에요']);
        }
        if (usesAir(data) && data.scenario && S.badAirLength > 0) {
            reasons.push(['😷', S.eco2Max >= ECO2_HIGH ? '공기가 탁한 구간이 있어요. 오래 머물지 말고 지나가세요'
                : '공기가 조금 답답한 구간이 있어요']);
        }
        reasons.push(['⏱️', tooFar ? '멀리 돌아가는 것보다 빨리 도착하는 편이 덜 지쳐요' : '가장 빠른 길이라 시간도 아낄 수 있어요', 'cost']);
        return {badge: climate === 'hot' ? '🌳' : climate === 'cold' ? '☀️' : '🌿', title, lead, reasons};
    }

    // ── 아래쪽: 자세한 수치 ──
    const fmtTemp = v => v === null ? '–' : v.toFixed(1) + '℃';
    const fmtCount = (s, level) => s.count[level] + '곳' + (s.length[level] >= 1 ? ' · ' + Math.round(s.length[level]) + 'm' : '');
    const signed = (value, unit) => (value > 0 ? '+' : value < 0 ? '−' : '±') + unit(Math.abs(value));
    function numberTable(list, recommended, climate, data) {
        const prefer = {low: (a, b) => a < b, high: (a, b) => a > b};
        const tempPrefer = climate === 'hot' ? 'low' : climate === 'cold' ? 'high' : null;
        const shadePrefer = !shadeEnabled() ? null : climate === 'hot' ? 'high' : climate === 'cold' ? 'low' : null;
        // [항목, 표시값, 비교값, 더 좋은 방향]
        const rows = [
            ['예상 시간', s => formatTime(s.route.estimated_time_sec), s => s.route.estimated_time_sec, 'low'],
            ['거리', s => s.route.distance_m + 'm', s => s.route.distance_m, 'low'],
            ['평균 기온', s => fmtTemp(s.avg), s => s.avg, tempPrefer],
            ['기온 범위', s => s.min === null ? '–' : s.min.toFixed(1) + '~' + s.max.toFixed(1) + '℃', null, null],
            ['불쾌 구간', s => fmtCount(s, 'uncomfortable'), s => s.length.uncomfortable, 'low'],
            ['주의 구간', s => fmtCount(s, 'caution'), s => s.length.caution, 'low'],
            ['그늘 구간', s => s.shade + 'm (' + Math.round(s.shadeRatio * 100) + '%)', s => s.shadeRatio, shadePrefer]
        ];
        if (data.route_mode === 'temperature_co2' && !data.scenario) {
            rows.push(['평균 CO₂', s => s.co2 === null ? '측정 없음' : Math.round(s.co2) + ' ppm', s => s.co2, 'low']);
        } else if (scenarioEco2(data)) {
            // 가상 eCO₂는 '온도 + CO₂' 기준에서만 경로에 반영되므로, 다른 기준에서는 비교 표시(초록) 없이 참고로만 보여 줍니다.
            const better = data.route_mode === 'temperature_co2' ? 'low' : null;
            rows.push(['평균 eCO₂ (가상)', s => s.eco2 === null ? '값 없음' : Math.round(s.eco2) + ' ppm', s => s.eco2, better]);
            rows.push(['eCO₂ 주의·불쾌', s => s.badAirLength >= 1 ? Math.round(s.badAirLength) + 'm' : '없음', s => s.badAirLength, better]);
        }
        rows.push(['센서 기반 구간', s => s.sensorSegments + ' / ' + s.segments, null, null]);

        const table = byId('explainTable');
        const head = document.createElement('thead'), headRow = head.insertRow();
        headRow.append(document.createElement('th'));
        list.forEach(s => {
            const th = document.createElement('th');
            th.textContent = list.length === 1 ? '이 경로'
                : (s.route.route_type === 'comfortable' ? '쾌적' : '최단') + (s === recommended ? ' ✓' : '');
            if (s === recommended && list.length > 1) th.className = 'pick';
            headRow.append(th);
        });
        const tbody = document.createElement('tbody');
        for (const [label, show, value, better] of rows) {
            const row = tbody.insertRow();
            row.insertCell().textContent = label;
            list.forEach((s, i) => {
                const cell = row.insertCell();
                cell.textContent = show(s);
                if (list.length === 2 && value && better) {
                    const mine = value(s), other = value(list[1 - i]);
                    if (mine !== null && other !== null && Math.abs(mine - other) > 1e-9 && prefer[better](mine, other)) {
                        cell.className = 'better';
                    }
                }
            });
        }
        table.replaceChildren(head, tbody);
    }
    function facts(list, recommended, climate, data, message) {
        const items = [];
        const scenario = data.scenario;
        items.push('경로 기준 ' + (CRITERIA[data.route_mode] || data.route_mode) + ' · '
            + (scenario ? "가상 시나리오 '" + scenario.id + "'" : '실시간 측정 기온'));
        const c = data.comparison;
        if (c?.same_route) {
            items.push('쾌적 경로가 최단 경로와 같은 길이에요');
        } else if (c) {
            if (c.within_time_limit === false) {
                items.push('쾌적 경로의 추가 시간이 허용 범위(5분 또는 최단 시간의 30% 중 큰 값)를 넘어 최단 경로를 먼저 보여 줘요');
            }
            items.push('최단 경로와 비교: 시간 ' + signed(c.additional_time_sec, formatTime)
                + ' · 거리 ' + signed(c.additional_distance_m, v => v + 'm')
                + (c.avoided_uncomfortable_segments ? ' · 불쾌 구간 ' + c.avoided_uncomfortable_segments + '곳 회피' : ''));
        }
        if (scenario) {
            const missing = scenario.unmapped_sensors?.length || 0;
            items.push('시나리오 센서 ' + (scenario.mapped_sensors?.length || 0) + '개 반영'
                + (missing ? ' · 보행로에 연결되지 않은 센서 ' + missing + '개는 제외' : ''));
            const sun = Date.parse(scenario.sun_time || '');
            if (Number.isFinite(sun)) items.push('그늘은 ' + readingTime.format(sun) + ' (KST) 해 위치로 계산');
            if (scenarioEco2(data)) {
                items.push(data.route_mode === 'temperature_co2'
                    ? '가상 eCO₂ 반영: 기온 가중치에 eCO₂ 벌점(' + ECO2_CAUTION + 'ppm 이상 +0.5, ' + ECO2_HIGH
                        + 'ppm 이상 +1.5)을 더해 경로를 골랐고, 구간 등급은 기온·eCO₂ 중 나쁜 쪽으로 매겼어요'
                    : "가상 eCO₂ 미반영: 이 시나리오에는 eCO₂ 값이 있지만 경로 기준이 '온도 + CO₂'일 때만 경로에 반영돼요");
                const sources = {};
                for (const seg of recommended.route.segments || []) {
                    if (seg.eco2_source && seg.eco2_source !== 'unavailable') sources[seg.eco2_source] = (sources[seg.eco2_source] || 0) + 1;
                }
                const text = Object.entries(sources).sort((a, b) => b[1] - a[1])
                    .map(([key, n]) => (SOURCE_NAMES[key] || key) + ' ' + n + '구간');
                if (text.length) items.push('eCO₂ 근거' + (list.length > 1 ? '(추천 경로)' : '') + ': ' + text.join(' · '));
            } else if (data.route_mode === 'temperature_co2') {
                items.push('온도 전용 시나리오라(eCO₂ 값 없음) CO₂는 비교에 쓰지 않았어요');
            }
        } else if (data.route_mode === 'temperature_co2') {
            const measured = list.some(s => s.co2Segments);
            items.push(measured ? 'CO₂ 측정 구간(최근 5분): ' + list.map(s => (list.length > 1
                ? (s.route.route_type === 'comfortable' ? '쾌적 ' : '최단 ') : '') + s.co2Segments + '곳').join(' · ')
                : '최근 5분 안에 CO₂ 측정값이 있는 구간이 없어 기온과 그늘만 반영됐어요');
        }
        // 서버에서 그늘 계산을 끄면(데모 모드 "shade": {"enabled": false}) 모든 구간의 shade_fraction이 비어 옵니다.
        const serverShade = data.routes.some(r => (r.segments || []).some(seg => seg.shade_fraction !== null && seg.shade_fraction !== undefined));
        if (data.route_mode !== 'shortest') {
            if (!shadeEnabled()) items.push("설정에서 '건물 그늘 반영'을 꺼 두어 그늘은 계산에서 뺐어요");
            else if (!serverShade) items.push('서버에서 건물 그늘 계산이 꺼져 있어(데모 모드 등) 그늘은 반영되지 않았어요');
            else if (climate === 'hot') items.push(SHADE_FROM + '℃가 넘는 구간에서는 그늘진 길을 우선했어요(더울수록 더 강하게)');
            else if (climate === 'cold') items.push(SUN_BELOW + '℃ 아래인 구간에서는 햇볕 드는 길을 우선했어요(추울수록 더 강하게)');
        }
        const sources = Object.entries(recommended.sources).sort((a, b) => b[1] - a[1])
            .map(([key, n]) => (SOURCE_NAMES[key] || key) + ' ' + n + '구간');
        if (sources.length) items.push('기온 근거' + (list.length > 1 ? '(추천 경로)' : '') + ': ' + sources.join(' · '));
        if (data.route_mode !== 'shortest') {
            items.push('쾌적 ' + COOL + '~' + WARM + '℃ · 주의 ' + COLD_LIMIT + '~' + COOL + '℃, ' + WARM + '~' + HOT_LIMIT
                + '℃ · 불쾌 ' + COLD_LIMIT + '℃ 이하, ' + HOT_LIMIT + '℃ 이상 (기본 기준)'
                + (usesAir(data) && data.scenario ? ' · eCO₂ 주의 ' + ECO2_CAUTION + 'ppm 이상, 불쾌 ' + ECO2_HIGH + 'ppm 이상' : ''));
        }
        if (message && message !== 'success') items.push('서버 판단: ' + message);
        byId('explainFacts').replaceChildren(...items.map(text => {
            const li = document.createElement('li');
            li.textContent = text;
            return li;
        }));
    }

    function render(data, message) {
        const list = data.routes.map(routeStats);
        const shortest = list.find(s => s.route.route_type === 'shortest') || list[0];
        const comfortable = list.find(s => s.route.route_type === 'comfortable');
        const c = data.comparison;
        const same = Boolean(c?.same_route), tooLong = c?.within_time_limit === false;
        const recommended = c?.recommended === 'shortest' ? shortest : comfortable || shortest;
        let story;
        if (!comfortable || !c || same) story = singleStory(shortest, data, message);
        else if (tooLong) story = detourStory(shortest, comfortable, data);
        else story = comfortStory(shortest, comfortable, data);
        if (same) list.splice(0, list.length, shortest);   // 같은 길이면 수치표는 한 열만
        byId('explainBadge').textContent = story.badge;
        byId('explainTitle').textContent = story.title;
        byId('explainLead').textContent = story.lead;
        byId('explainReasons').replaceChildren(...story.reasons.map(([icon, text, kind]) => {
            const li = document.createElement('li');
            if (kind) li.className = kind;
            const ico = document.createElement('span');
            ico.className = 'ico';
            ico.setAttribute('aria-hidden', 'true');
            ico.textContent = icon;
            li.append(ico, document.createTextNode(text));
            return li;
        }));
        const climate = climateOf(shortest);
        numberTable(list, recommended, climate, data);
        facts(list, recommended, climate, data, message);
        byId('explainPeek').textContent = story.title;
    }

    // ── 결과 시트를 끝까지 내린 뒤 한 번 더 위로 밀면 추천 이유 창이 열립니다 ──
    const mainSheet = byId('sheet');
    let pullY = null;
    mainSheet.addEventListener('touchstart', event => {
        pullY = null;
        if (!current || BottomPopup.openPopup || byId('routesPanel').hidden || mainSheet.classList.contains('collapsed')
            || event.target.closest('.popup-peek, #sheetGrip, #sheetPeek')) return;
        const atBottom = mainSheet.scrollTop + mainSheet.clientHeight >= mainSheet.scrollHeight - 2;
        if (atBottom) pullY = event.touches[0].clientY;
    }, {passive: true});
    mainSheet.addEventListener('touchmove', event => {
        if (pullY !== null && pullY - event.touches[0].clientY > 70) { pullY = null; popup.open(); }
    }, {passive: true});
    mainSheet.addEventListener('touchend', () => { pullY = null; });

    window.prepareExplain = (data, message) => {
        current = {data, message};
        try {
            render(data, message);
            peek.hidden = false;
        } catch (error) {   // 설명을 만들지 못해도 경로 결과는 그대로 씁니다.
            console.error(error);
            current = null;
            peek.hidden = true;
        }
    };
    window.resetExplain = () => {
        popup.close(false);
        current = null;
        peek.hidden = true;
    };
    // 현재 기온·CO₂ 창(climate.js)도 같은 경로 요약 수치를 씁니다.
    window.routeMetrics = {stats: routeStats, sourceNames: SOURCE_NAMES, thresholds: {COLD_LIMIT, COOL, WARM, HOT_LIMIT}};
})();
