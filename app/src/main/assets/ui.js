const byId = id => document.getElementById(id);
const status = byId('status');
const base = byId('base');
let map, sensorLayer, routeLayer, currentSensor;
const selected = {}, pins = {}, pending = new Map();
let choosing = 'start', nextId = 0;
base.value = localStorage.getItem('server') || '';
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
    status.textContent = key === 'start' ? '지도에서 출발지를 선택하세요.' : '지도에서 목적지를 선택하세요.';
}
function setup() {
    if (!window.L) {
        status.textContent = '지도 라이브러리를 불러오려면 인터넷 연결이 필요합니다.';
        return;
    }
    map = L.map('map').setView([36.629,127.455], 16);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);
    sensorLayer = L.layerGroup().addTo(map);
    routeLayer = L.layerGroup().addTo(map);
    map.on('click', ({latlng}) => {
        selected[choosing] = {latitude:latlng.lat, longitude:latlng.lng};
        if (pins[choosing]) pins[choosing].remove();
        pins[choosing] = L.circleMarker(latlng,{radius:8,color:'#123b31',fillOpacity:1})
            .bindTooltip(choosing === 'start' ? '출발' : '도착',{permanent:true}).addTo(map);
        routeLayer.clearLayers();
        byId('results').replaceChildren();
        if (choosing === 'start') mode('destination');
        else status.textContent = '경로 비교를 눌러 주세요.';
        byId('go').disabled = !(selected.start && selected.destination);
    });
    byId('start').onclick = () => mode('start');
    byId('destination').onclick = () => mode('destination');
    if (base.value) connect();
}
async function connect() {
    if (!map) return;
    try {
        const {data} = await api('sensors/latest');
        localStorage.setItem('server', base.value.trim());
        sensorLayer.clearLayers();
        for (const sensor of data.sensors) {
            const label = document.createElement('span');
            label.textContent = sensor.sensor_id + (sensor.status === 'maintenance' ? ' · 센서 점검중' : '');
            L.circleMarker([sensor.latitude,sensor.longitude],{radius:5,color:'#a4542b',bubblingMouseEvents:false})
                .bindTooltip(label).on('click', () => showTrend(sensor.sensor_id)).addTo(sensorLayer);
        }
        status.textContent = data.sensors.length ? '서버 연결됨 · 지도에서 출발지와 목적지를 선택하세요.'
            : '서버 연결됨 · 등록된 센서 좌표가 없습니다.';
        if (data.coordinate_issues?.length) status.textContent += ' 좌표 충돌: '+data.coordinate_issues.join(', ');
    } catch(error) { status.textContent=error.message; }
}
async function compare() {
    const go = byId('go');
    go.disabled = true;
    status.textContent = '경로를 계산하는 중입니다.';
    try {
        const {data,message} = await api('routes/recommend', selected);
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
            results.append(card);
        }
        if (lines.length) map.fitBounds(L.featureGroup(lines).getBounds(),{padding:[20,20]});
        const c = data.comparison;
        status.textContent = c ? '시간 차 '+c.additional_time_sec+'초 · 거리 차 '+c.additional_distance_m
            +'m · 불쾌 '+c.avoided_uncomfortable_segments+'구간 회피' : message;
    } catch(error) { status.textContent=error.message; }
    finally { go.disabled=false; }
}
async function showTrend(sensor) {
    currentSensor = sensor;
    byId('trends').hidden=false;
    byId('sensorName').textContent=sensor;
    const chart=byId('chart'), ctx=chart.getContext('2d');
    ctx.clearRect(0,0,chart.width,chart.height);
    try {
        const {data}=await api('sensors/'+encodeURIComponent(sensor)+'/trend?day_type='+byId('day').value);
        if (currentSensor!==sensor) return;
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
    } catch(error) { byId('trendStatus').textContent=error.message; }
}
byId('connect').onclick=connect;
byId('go').onclick=compare;
byId('day').onchange=()=>showTrend(currentSensor);
setup();

