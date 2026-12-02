const byId = id => document.getElementById(id);
const status = byId('status');
const base = byId('base');
const showSensors = byId('showSensors');
const defaultServer = 'https://dust-darkening-darling.ngrok-free.dev';
const readingTime = new Intl.DateTimeFormat('ko-KR', {
    timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
});
let map, sensorLayer, routeLayer, currentSensor, sensorRefresh, sensorRequest = 0, trendRequest = 0;
const selected = {}, pins = {}, activeBuildings = {}, pending = new Map(), sensors = new Map();
let choosing = 'start', nextId = 0, startLookup, lookupSequence = 0, pointRevision = 0;
base.value = localStorage.getItem('server') || defaultServer;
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
function mode(key) {
    choosing = key;
    for (const name of ['start','destination']) byId(name).classList.toggle('active',name===key);
    status.textContent = '지도나 건물 번호를 눌러 ' + (key === 'start' ? '출발지' : '목적지') + '를 선택하세요.';
}
function selectPoint(key, latlng, place, building) {
    pointRevision++;
    selected[key] = {latitude:latlng.lat, longitude:latlng.lng};
    if (pins[key]) pins[key].remove();
    activeBuildings[key]?.getElement()?.classList.remove('selected-' + key);
    activeBuildings[key] = building;
    if (building) {
        pins[key] = undefined;
        building.getElement()?.classList.add('selected-' + key);
    } else {
        pins[key] = L.circleMarker(latlng,{radius:8,color:key === 'start' ? '#123b31' : '#335dd9',fillOpacity:1})
            .addTo(map);
    }
    byId(key + 'Name').textContent = place || '지도에서 선택한 위치';
    routeLayer.clearLayers();
    byId('results').replaceChildren();
    if (key === 'start' && !selected.destination) mode('destination');
    else if (!selected.start) mode('start');
    else status.textContent = '경로 비교를 눌러 주세요.';
    byId('go').disabled = !(selected.start && selected.destination);
}
function cancelStartLookup() {
    if (!startLookup) return;
    clearTimeout(startLookup.timer);
    byId('gpsStart').disabled = false;
    CampusBluetooth.cancelCurrentLocation();
    startLookup = undefined;
}
function beginStartLookup() {
    cancelStartLookup();
    const id = ++lookupSequence;
    byId('gpsStart').disabled = true;
    status.textContent = '휴대폰의 위치를 확인하는 중입니다.';
    startLookup = {id};
    armLocationTimer(id, 60000);
    CampusBluetooth.findCurrentLocation(id);
}
function armLocationTimer(id, timeout) {
    clearTimeout(startLookup.timer);
    startLookup.timer = setTimeout(() => {
        if (startLookup?.id !== id) return;
        cancelStartLookup();
        status.textContent = '현재 위치를 가져오지 못했습니다. GPS를 다시 시도하거나 지도에서 출발지를 선택해 주세요.';
    }, timeout);
}
window.receiveLocationProgress = (id, message, searching) => {
    if (startLookup?.id !== id) return;
    status.textContent = message;
    if (searching) armLocationTimer(id, 31000);
};
window.receiveCurrentLocation = (id, coordinates, message, accuracy) => {
    if (startLookup?.id !== id) return;
    cancelStartLookup();
    const bounds = L.latLngBounds([36.6225972, 127.4499818], [36.6337319, 127.4634806]);
    if (coordinates && bounds.contains(coordinates)) {
        selectPoint('start', L.latLng(coordinates), '현재 위치');
        map.setView(coordinates, Math.max(17, map.getZoom()));
        if (accuracy > 40) status.textContent = '현재 위치 오차 약 ' + accuracy + 'm · ' + status.textContent;
    } else {
        mode('start');
        const reason = coordinates ? '현재 위치가 캠퍼스 경로 안내 범위 밖입니다.' : message;
        status.textContent = reason + ' 지도나 건물 번호에서 출발지를 선택해 주세요.';
    }
};
window.receiveCollectionStatus = (active, message) => {
    byId('collectionStatus').textContent = message;
    byId('stopCollection').hidden = !active;
};
function setup() {
    if (!window.L) {
        status.textContent = '지도 라이브러리를 불러오려면 인터넷 연결이 필요합니다.';
        return;
    }
    map = L.map('map').setView([36.629,127.455], 16);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);
    sensorLayer = L.layerGroup();
    routeLayer = L.layerGroup().addTo(map);
    for (const [code, name, lat, lng, walkLat, walkLng] of campusBuildings) {
        const label = code + ' ' + name;
        const width = 14 + code.length * 6;
        const number = L.divIcon({className:'building-number', html:code, iconSize:[width,22]});
        const marker = L.marker([lat,lng],{icon:number, title:label, alt:label, bubblingMouseEvents:false}).addTo(map);
        marker.getElement().setAttribute('aria-label', label);
        const tooltip = document.createElement('span');
        tooltip.textContent = label;
        marker.bindTooltip(tooltip).on('click', () => {
            cancelStartLookup();
            selectPoint(choosing, L.latLng(walkLat, walkLng), label, marker);
        });
    }
    map.on('click', ({latlng}) => { cancelStartLookup(); selectPoint(choosing, latlng); });
    byId('start').onclick = () => { cancelStartLookup(); mode('start'); };
    byId('destination').onclick = () => { cancelStartLookup(); mode('destination'); };
    byId('gpsStart').onclick = beginStartLookup;
    showSensors.onchange = () => {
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
    byId('stopCollection').onclick = () => CampusBluetooth.stopRoute();
    CampusBluetooth.status();
    if (base.value) connect();
}
function measurementText(sensor) {
    if (!Number.isFinite(sensor.temperature)) return '기온 측정값 없음';
    const time = Date.parse(sensor.measured_at);
    const kind = sensor.fresh ? '최근 측정' : '마지막 측정';
    return kind + ' ' + sensor.temperature.toFixed(1) + '℃'
        + (Number.isFinite(time) ? ' · ' + readingTime.format(time) + ' (KST)' : '');
}
async function connect(announce = true) {
    if (!map) return;
    const request = ++sensorRequest;
    const revision = pointRevision;
    const lookup = lookupSequence;
    try {
        const {data} = await api('sensors/latest');
        if (request !== sensorRequest) return;
        localStorage.setItem('server', base.value.trim());
        sensorLayer.clearLayers();
        sensors.clear();
        for (const sensor of data.sensors) {
            sensors.set(sensor.sensor_id, sensor);
            const label = document.createElement('span');
            label.textContent = sensor.sensor_id + ' · ' + measurementText(sensor)
                + (sensor.status === 'maintenance' ? ' · 센서 점검중' : '');
            L.circleMarker([sensor.latitude,sensor.longitude],{radius:5,color:'#a4542b',bubblingMouseEvents:false})
                .bindTooltip(label).on('click', () => showTrend(sensor.sensor_id)).addTo(sensorLayer);
        }
        if (currentSensor && sensors.has(currentSensor)) {
            byId('sensorMeasurement').textContent = measurementText(sensors.get(currentSensor));
        }
        if (announce && !startLookup && revision === pointRevision && lookup === lookupSequence) {
            status.textContent = data.sensors.length ? '서버 연결됨 · 지도나 건물 번호를 눌러 출발지와 목적지를 선택하세요.'
                : '서버 연결됨 · 등록된 센서 좌표가 없습니다.';
            if (data.coordinate_issues?.length) status.textContent += ' 좌표 충돌: '+data.coordinate_issues.join(', ');
        }
    } catch(error) {
        if (announce && request === sensorRequest && !startLookup
                && revision === pointRevision && lookup === lookupSequence) status.textContent=error.message;
    }
}
async function compare() {
    const go = byId('go');
    const revision = pointRevision;
    go.disabled = true;
    status.textContent = '경로를 계산하는 중입니다.';
    try {
        const {data,message} = await api('routes/recommend', selected);
        if (revision !== pointRevision) return;
        routeLayer.clearLayers();
        const results = byId('results');
        results.replaceChildren();
        const lines = [];
        for (const route of data.routes) {
            const comfort = route.route_type === 'comfortable';
            const line = L.geoJSON(route.geometry,{style:{color:comfort?'#087f62':'#335dd9',weight:5,
                dashArray:comfort?'8 8':null}}).addTo(routeLayer);
            lines.push(line);
            route.segments?.forEach((edge,index) => {
                if(edge.data_type !== 'estimated') return;
                const [a,b] = route.geometry.coordinates.slice(index,index+2);
                L.polyline([[a[1],a[0]],[b[1],b[0]]],{opacity:0.01,weight:12})
                    .bindTooltip(edge.temperature === null ? '추정 근거 없음' : '추정 '+edge.temperature.toFixed(1)+'℃')
                    .addTo(routeLayer);
            });
            const card = document.createElement('div');
            card.className = 'card ' + route.route_type;
            const estimated = route.segments?.filter(e=>e.data_type==='estimated').length || 0;
            card.textContent = (comfort?'쾌적':'최단')+' · '+route.distance_m+'m · '+Math.floor(route.estimated_time_sec/60)
                +'분 '+route.estimated_time_sec%60+'초 · 추정 '+estimated+'구간';
            const start = document.createElement('button');
            start.textContent = '이 경로 안내 시작';
            start.onclick = () => CampusBluetooth.startRoute(JSON.stringify(route));
            card.append(start);
            results.append(card);
        }
        if (lines.length) map.fitBounds(L.featureGroup(lines).getBounds(),{padding:[20,20]});
        const c = data.comparison;
        status.textContent = c ? '시간 차 '+c.additional_time_sec+'초 · 거리 차 '+c.additional_distance_m
            +'m · 불쾌 '+c.avoided_uncomfortable_segments+'구간 회피' : message;
    } catch(error) { if (revision === pointRevision) status.textContent=error.message; }
    finally { go.disabled=!(selected.start && selected.destination); }
}
async function showTrend(sensor) {
    if (!showSensors.checked || !sensors.has(sensor)) return;
    const request = ++trendRequest;
    currentSensor = sensor;
    byId('trends').hidden=false;
    byId('sensorName').textContent=sensor;
    byId('sensorMeasurement').textContent=measurementText(sensors.get(sensor));
    const chart=byId('chart'), ctx=chart.getContext('2d');
    ctx.clearRect(0,0,chart.width,chart.height);
    try {
        const {data}=await api('sensors/'+encodeURIComponent(sensor)+'/trend?day_type='+byId('day').value);
        if (currentSensor!==sensor || request !== trendRequest) return;
        byId('trendStatus').textContent=data.valid?'관측 '+data.observed_days+'일':'유효 관측이 5일 미만입니다.';
        const series=[['temperature_mean','기온 (℃)','#087f62'],['co2_mean',data.co2_type+' (ppm)','#335dd9']];
        series.forEach(([key,label,color],index)=>{
            const values=data.hours.filter(h=>h[key]!==null);
            if (!values.length) return;
            const low=Math.min(...values.map(h=>h[key])), high=Math.max(...values.map(h=>h[key]));
            const y0=index*103;
            ctx.font='14px sans-serif';ctx.fillStyle=color;
            ctx.fillText(label+'  '+low.toFixed(1)+' ~ '+high.toFixed(1),8,y0+15);
            ctx.strokeStyle=color;ctx.beginPath();
            values.forEach((h,i)=>{
                const x=18+22*h.hour,y=y0+85-55*(h[key]-low)/(high-low||1);
                i?ctx.lineTo(x,y):ctx.moveTo(x,y);
            });
            ctx.stroke();ctx.fillText('0시',8,y0+101);ctx.fillText('23시',512,y0+101);
        });
    } catch(error) { if (currentSensor===sensor && request===trendRequest) byId('trendStatus').textContent=error.message; }
}
byId('connect').onclick=() => connect();
byId('go').onclick=compare;
byId('day').onchange=()=>showTrend(currentSensor);
setup();

