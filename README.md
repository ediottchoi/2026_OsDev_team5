# 충북대학교 개신캠퍼스 쾌적 경로 추천

`app/`은 독립 Android Studio 프로젝트이며 `server/`는 독립 Python/FastAPI 프로젝트입니다. 서버가 공용 센서 API와 SQLite를 관리합니다. 앱에서는 지도에서 출발지와 목적지를 선택하고 최단·쾌적 경로, 거리, 시간, 회피 구간 및 추정 구간을 비교합니다. 센서 마커를 누르면 평일·주말의 시간대별 경향을 확인할 수 있습니다.

## 1. Windows에서 서버 준비

PowerShell에서 저장소의 `server` 폴더로 이동합니다. Python 3.10 이상이 필요합니다.

```powershell
cd server
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 2. 공용 API 키 설정

`server/settings.local.json`을 UTF-8로 만들고 공용 센서 API 주소와 팀 키를 입력합니다. `sensor_api`가 없으면 센서 동기화가 시작되지 않아 센서 좌표와 측정값이 들어오지 않습니다. 최신 조회는 키가 없어도 실행됩니다. 과거 조회와 누락 복구, 보정 모델 입력에는 키가 필요합니다.

```json
{"sensor_api":"http://203.255.81.72:10021","api_key":"발급받은 팀 키","kma_api_key":"기상청 API허브 인증키"}
```

`server/settings.local.json.example`을 복사해 `settings.local.json`으로 만들고 키를 채우세요. 키 값은 GitHub에 올리지 않으므로(`.gitignore`) 팀 단톡방에서 받아 각자 넣습니다.

API에 접속할 수 없는 환경에서 오프라인 검증을 할 때는 같은 파일에 `"sync": false`를 추가합니다. 기본 DB는 `server/data/campus.sqlite3`입니다. 다른 위치를 쓰려면 같은 설정에 `database`를 추가합니다. 절대 경로를 JSON에 넣을 때는 `D:/data/campus.sqlite3`처럼 슬래시를 사용하세요. 키와 설정, CSV, DB와 WAL 파일은 Git에서 제외됩니다.

## 3. 과거 센서 CSV와 청주 ASOS 시간자료 가져오기

ZIP은 압축을 푼 뒤 개별 센서 파일 또는 `all_sensors.csv`를 사용합니다. 데이터를 넣은 날짜와 무관하게 실측의 유효성은 측정 시각을 기준으로 계산됩니다. 날짜만 지정하면 KST 자정이며 종료 시각은 제외합니다.

```powershell
.\.venv\Scripts\python.exe sensors.py import-csv "D:\자료\merged\sensor_07.csv"
.\.venv\Scripts\python.exe weather.py "D:\자료\CJ_09051004.csv"
.\.venv\Scripts\python.exe sensors.py latest
.\.venv\Scripts\python.exe sensors.py history "sensor 07" 2026-11-15 2026-11-22
```

공용 서버 호출량을 공유하므로 서버가 켜진 동안 같은 키로 과거 조회 CLI를 병행하지 마세요. 과거 데이터는 센서 한 대·최대 7일·페이지당 5,000행으로 요청하고 커서를 끝까지 순회합니다. 센서·수집방식·원시 시각으로 중복을 제거합니다. 최신 API는 초 단위, 과거 API는 소수점 이하 시각을 반환하므로 두 시각이 다르면 별개의 레코드로 남을 수 있습니다.

서버는 현재 온도 추정에 최근 청주 ASOS 131 시간자료를 사용합니다. 기상청 ASOS 시간 CSV에는 지점, 일시, 기온(°C) 열이 필요합니다. 로컬 설정의 `kma_api_key`에 기상청 API허브 시간자료 인증키를 추가하면 한 시간마다 청주 최신 관측을 가져옵니다. 인증키 없이 운영할 때는 새 CSV를 넣어 주세요. 기온 자료와 신선한 실측이 모두 없으면 추정 근거가 없다고 표시하며 비용 배수 1.0을 적용합니다. 첨부된 청주 CSV는 2026-09-05~10-04로, 전체 ZIP의 11월 구간까지 검증하려면 같은 기간으로 ASOS 자료를 확장합니다.

## 4. Windows 서버 실행

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log
```

PC에서 `http://127.0.0.1:8000/health`를 열어 `graph_ready`가 `true`인지 확인합니다. 시작 시 저장된 개신캠퍼스 그래프를 읽고 연결 가능한 100쌍에서 A*와 Dijkstra의 비용·시간을 비교합니다. 기준을 통과한 경우에만 A*를 쾌적 경로 탐색에 사용합니다.

## 5. Android Studio와 같은 Wi-Fi의 실제 휴대폰

1. Android Studio에서 `app/` 폴더를 엽니다. Android Gradle Plugin 9.1.1·Gradle 9.6.0을 쓰며, Android Studio 내장 JDK와 Android SDK Platform 37로 Sync합니다. 명령줄에서는 `JAVA_HOME`을 Android Studio의 `jbr` 폴더, `ANDROID_HOME`을 Android SDK 폴더로 두고 `.\gradlew.bat assembleDebug`를 실행하면 `build/outputs/apk/debug/CampusComfort-debug.apk`가 만들어집니다. 빌드 없이 설치하려면 저장소의 `CampusComfort-debug.zip`을 풀어 APK를 휴대폰에 설치합니다.
2. 휴대폰에서 개발자 옵션과 USB 디버깅을 켠 뒤 USB로 PC에 연결하고, Android Studio에서 해당 기기를 선택해 Run을 누릅니다. 최소 버전은 Android 10입니다.
3. Windows에서 `ipconfig`를 실행해 현재 Wi-Fi 어댑터의 IPv4 주소를 찾습니다. `192.168.0.42`라면 앱의 PC 서버에 `http://192.168.0.42:8000`을 입력합니다.
4. 같은 Wi-Fi의 휴대폰 브라우저에서 먼저 `http://192.168.0.42:8000/health`를 확인합니다. Windows 방화벽에서 프라이빗 네트워크의 TCP 8000 접근이 가능한지 확인합니다. 학교·게스트 Wi-Fi에서 기기 간 통신이 차단되면 기기 간 통신을 허용하는 사설 Wi-Fi를 사용합니다.
5. 앱에서 **연결**을 누르고 지도에서 출발지와 목적지를 선택한 뒤 **경로 비교**를 누릅니다. 배경 지도와 Leaflet을 표시하려면 휴대폰 인터넷이 필요합니다.

### GPS 출발지와 경로 센서 수집

- **GPS로 출발지 찾기**는 휴대폰의 정확한 위치 권한을 사용합니다. 지도에서 직접 고르거나, [충북대학교 개신캠퍼스 맵](https://www.cbnu.ac.kr/www/selectWebCampusList.do?key=644)의 건물 번호를 눌러 출발지·목적지를 선택할 수도 있습니다. 건물 번호로 선택한 경로는 해당 건물과 가까운 OSM 보행로에서 시작하거나 끝납니다.

- **센서 표시**를 켜면 지도에서 센서 위치를 볼 수 있습니다. 센서를 누르면 서버에서 받은 최신 측정 기온·시각과 경향 그래프가 표시됩니다.
- **경로 비교** 결과 위에는 경로 기준(`최단`·`온도`·`온도 + CO₂`)과 데이터 종류(`실시간`·`가상 시나리오`) 칩만 표시합니다. 결과 시트 맨 아래 **이 경로를 추천한 이유**를 누르거나 위로 밀어 올리면 설명 창이 열립니다. 위쪽에는 숫자 없이 읽기 쉬운 이유(더운 곳 회피, 그늘, 공기, 걷는 시간), 아래쪽 **자세한 수치**에는 최단·쾌적 경로의 시간·거리·평균/범위 기온·불쾌/주의 구간·그늘 구간·CO₂·센서 기반 구간 비교표와 판단 근거(시나리오 반영 센서, 그늘 반영 여부, 쾌적 기준)를 보여 줍니다. 아래로 끌어내리거나 바깥·뒤로 가기를 누르면 닫힙니다.
- 그 아래 **지금 이 길의 기온 · CO₂** 막대를 열면 선택한 경로의 평균 기온(서버 보정 구간 기온의 구간 길이 가중 평균)과 평균 CO₂(경로 위 센서의 최근 5분 값, 없으면 경로 100m 안 센서의 최근 1시간 값을 참고로 표시, eCO₂ 제외)를 큰 숫자와 쉬운 말(걷기 좋아요·조금 더워요 / 맑아요·보통이에요 등)로 보여 줍니다. 경로가 둘이면 경로별 값도 함께 보여 주며 누르면 그 경로를 선택합니다. 가상 시나리오에서는 실측 CO₂ 대신, 시나리오에 `eco2_ppm` 열이 있으면 가상 eCO₂를 표시하고 없으면 표시하지 않습니다.
- 아래 시트 위 손잡이를 아래로 끌면 시트가 한 줄 요약으로 접혀 지도가 넓게 보이고, 위로 끌거나 누르면 다시 펼칩니다.
- 길 안내 중 내 위치 화살표는 휴대폰이 받은 실제 좌표(GPS)에 그리고, 위치 오차를 옅은 원으로 보여 줍니다. 가상 시나리오로 비교한 경로도 안내할 수 있습니다.
- 길 안내 중 경로를 벗어나면(35m + GPS 오차 절반을 2번 연속, 또는 80m 이상) 경로는 바꾸지 않고 "경로를 벗어났어요" 배너를 보여 주며, 남은 시간·도착 예정만 돌아갈 거리까지 넣어 다시 계산합니다. 경로로 돌아오면 이어서 안내합니다.
- **경로 비교** 결과에서 **이 경로 안내 시작**을 누르면 해당 경로에 매핑된 센서(sensor 01~34 중 경로 위의 센서)를 수집합니다. 센서는 번호로만 구분하며, BLE 이름이 "sensor 07"처럼 번호 형식이면 자동으로 인식합니다. 수집은 예상 시간의 1.5배가 지나거나 도착 센서를 감지하면 끝납니다. 화면이나 알림의 **센서 수집 중단**으로 종료할 수 있습니다. 알림에서 중단하려면 Android 알림 권한을 허용합니다.
- 수집 기록은 공용 센서 API로 전송합니다. 연결이 없으면 기기에 최대 500건을 24시간 보관하고 연결이 복구되면 재시도합니다. BLE 서비스 데이터는 오픈소스 센서(opensrc1~5) 13바이트와 연구실 센서(sensor NN) 4바이트(co2 + 기온×100, 명세의 8바이트도 지원)를 읽습니다.

### 시연용 가상 시나리오

- 서버의 `server/data/scenarios.csv`에 가상 기온을 두면 실측 대신 그 값으로 경로를 비교할 수 있습니다. `server/scenarios.csv.example`을 복사해 씁니다. 열은 `scenario_id,sensor_id,temperature_c`이고 센서 칸이 빈 행이 그 시나리오의 기본 기온입니다. 센서 값은 실시간 모드와 같이 센서 주변 50m(`neighbor_temperature_radius_m`) 구간까지 적용합니다.
- 앱에서는 상단 바를 눌러 여는 **설정 및 상태** 화면 맨 아래 **시연용 온도·eCO2 데이터**에서 고릅니다. 메인 화면에는 표시하지 않으며, 결과 화면에 `가상 시나리오` 칩이 표시되고(시나리오 이름·반영 센서는 추천 이유 창의 자세한 수치에 표시) 그 결과로도 안내를 시작할 수 있습니다. 앱을 다시 열면 실시간으로 돌아갑니다.
- 예제의 12월 시나리오 3종은 청주 12월 평년값(1991~2020, 평균 0.6℃·최고 5.4℃·최저 -3.7℃)을 기본 기온으로 잡은 가상 값입니다. 가장 가까운 건물이 남쪽에 있는 센서는 그늘(-1.5~-3.5℃), 북쪽에 있는 센서는 양지(+0.5~+5℃), 건물에서 70m 넘게 떨어진 센서는 개활지로 가정했습니다. 실제 측정값이 아닙니다.
- 시나리오에 쓴 센서의 좌표가 서버 DB에 있어야 합니다. `sensor_api`를 설정하고 서버를 켠 뒤 1분쯤 지나면 연결됩니다.
- **가상 eCO2**: 선택 열 `eco2_ppm`(400~60000)을 적으면 그 시나리오는 eCO2도 경로에 반영합니다. 1000ppm 이상은 주의(벌점 0.5), 2000ppm 이상은 불쾌(벌점 1.5)로 보고(`scenario_eco2_thresholds`), 센서가 직접 붙지 않은 구간은 반경 `neighbor_eco2_radius_m`(기본 50m) 안의 가장 가까운 센서 값을 씁니다. 앱의 경로 기준이 **온도 + CO₂**일 때만 반영되며, 추천 이유 창의 자세한 수치에 `가상 eCO₂ 반영`(벌점 기준·근거 센서)과 경로별 평균 eCO₂(가상)·주의/불쾌 거리가, **기온 · eCO₂** 창에는 선택한 경로의 평균 가상 eCO₂가 표시됩니다. 실시간 CO2 모델과는 별개입니다.
- 예제의 `01 센서별 분포 A`~`05 센서별 분포 E`는 센서 34대에 가상 기온(22~36℃)과 eCO2(600~2600ppm)를 다르게 배치해, 데모 출발·도착지에서 다섯 시나리오가 서로 다른 경로를 내도록 만든 값입니다.

### 데모 모드 (서로 다른 경로 5개)

- 실제 센서 서버와 동기화하지 않고 데모 DB(`server/data/demo-five-routes.sqlite3`)와 데모 시나리오 5개(`server/data/scenarios.five-routes.csv`)만 씁니다. 설정은 `server/settings.demo.json`입니다.
- 데모 DB의 센서 좌표는 **가상 배치**입니다(`server/data/demo-sensor-positions.csv`, 실제 위치와 다르며 실제로 없는 센서 7대 포함). 결과를 실제 측정처럼 발표하지 않습니다.
- 데모에서는 시각에 따라 경로가 바뀌지 않도록 건물 그늘을 끕니다(`"shade": {"enabled": false}`).
- 켜는 방법 (PowerShell, `server` 폴더에서):

```powershell
$env:CAMPUS_SETTINGS = "settings.demo.json"; .\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-access-log
```

- 앱의 **설정 및 상태 → 시연용 온도·eCO2 데이터**에서 시나리오를 고르고 **데모 출발·도착 적용**을 누른 뒤 경로 비교를 누릅니다. 이 버튼은 평소 설정으로 켠 서버에서도 보입니다(좌표는 `settings.demo.json`에서 읽음). 다만 평소 모드는 실제 센서 위치를 쓰므로, 연속 온도 배수를 적용하면 다섯 시나리오가 각각 경로를 반환해도 일부 시나리오의 추천 경로가 겹칠 수 있습니다. 평소처럼 쓰려면 새 PowerShell 창에서 켜거나 `Remove-Item Env:CAMPUS_SETTINGS`로 되돌립니다.
- 확인: `server` 폴더에서 `.\.venv\Scripts\python.exe -m unittest test_scenarios` (7개 테스트).

### 연속 온도 배수

기본 선호 온도는 15℃입니다. 서버 전체에 다른 값을 적용하려면 `settings.local.json`에 `"preferred_temperature_c": 18`처럼 추가합니다. 선호 온도 ±2℃에서는 배수 1.0을 사용합니다. 여유 범위 바깥에서는 편차 1℃당 0.08씩 증가하고, 여유 범위를 뺀 편차가 16℃를 넘으면 증가폭이 줄면서 배수 3.0에 가까워집니다. 기본값에서 31℃는 2.12, 33℃는 2.28입니다. 온도 자료가 없는 구간은 1.0입니다.

비용 계산은 실시간과 시나리오에서 같은 식을 사용합니다. 기존 쾌적·주의·불쾌 등급은 표시용으로 유지합니다. 최단 경로는 거리 기준입니다.

### 건물 그늘 반영

- 서버는 `server/osm/buildings.json`(OpenStreetMap 건물 448동의 윤곽·높이·층수, © OpenStreetMap contributors, ODbL)과 태양 위치로 건물 그림자를 계산해 구간마다 그늘 비율(0~1)을 구합니다. 10분마다 다시 계산하며 한 번에 약 0.1초 걸립니다. 높이는 `height` → `levels`×3.5m → 기본값(온실·창고 4m, 그 외 10m) 순서로 정합니다. 해가 고도 3° 아래이면(밤) 반영하지 않습니다.
- 더울 때(구간 온도 ≥ 28℃)는 햇볕 구간을, 추울 때(≤ 5℃)는 그늘 구간을 피하도록 쾌적 경로 비용에 배수를 더 곱합니다. 그 사이 기온에서는 그늘을 반영하지 않습니다.
  - 더울 때: `1 + (sun_factor − 1) × 햇볕 비율`, 기본 `sun_factor` 2.0
  - 추울 때: `1 + (shadow_factor − 1) × 그늘 비율`, 기본 `shadow_factor` 1.5
  - 그늘 배수는 온도 비용에만 곱합니다. `온도 + CO₂` 기준에서는 `보행 시간 × (온도 배수 × 그늘 배수 + CO₂ 벌점)`으로, CO₂ 벌점은 그늘과 상관없이 그대로 더합니다.
- 설정: `settings.local.json`의 `"shade": {"enabled": true, "sun_factor": 2.0, "shadow_factor": 1.5}`. `enabled: false`이면 끕니다. 경로 요청에 `shade_factor`(1~4)를 보내면 그 요청만 두 배수를 그 값으로 바꾸며, 1이면 그늘을 무시합니다.
- 구간 응답에 `shade_fraction`, `shade_preference`(`shade`·`sun`·null), `comfort_multiplier`, `shade_multiplier`가, 경로 응답에 `shaded_distance_m`(그늘 구간 길이 합)이 추가됩니다. 시연 시나리오에도 같은 방식으로 적용됩니다.
- 기본 배수 2.0·1.5는 가정값입니다. 나무 그늘은 반영하지 않으므로 여름 한낮(태양 고도 60° 이상)에는 효과가 작습니다.
- **시나리오 해 시각**: 시나리오 CSV의 선택 열 `sun_time`(예: `2026-07-20T14:00`, 한국 시간)을 적으면 그 시나리오는 그 시각의 해 위치로 그림자를 계산합니다. 12월에도 "폭염 시연"을 여름 해 기준으로 보여줄 수 있습니다. 비워 두면 지금 시각의 해를 씁니다. 예제 CSV에는 시나리오 이름의 시각을 적어 두었습니다.


## 분석과 현장 검증

```powershell
.\.venv\Scripts\python.exe analysis_tools.py audit
.\.venv\Scripts\python.exe analysis_tools.py evaluate 2026-09-05 2026-10-05
.\.venv\Scripts\python.exe analysis_tools.py fit 2026-09-05 2026-10-05 --split 2026-09-28 --output data/calibration.json
.\.venv\Scripts\python.exe analysis_tools.py backup data/backup.sqlite3
```

- `audit`은 공용 최신 API에서 확인한 좌표만 매핑에 사용하며 좌표 누락, 충돌, 50m 초과 센서를 보고합니다. `osm/connectivity.json`에는 내려받은 그래프의 연결 성분과 확인용 OSM 정점이 있습니다. 끊긴 곳에 인위적인 연결선을 만들지 않았습니다.
- `evaluate`는 마지막 7일의 센서와 관측소 간 온도 차이를 학습에서 제외한 후, 센서의 시간 평균과 추정값의 MAE를 비교합니다. CSV에 센서 기록과 관측소 시간자료가 동시에 있는 시간만 대상입니다.
- `fit`은 SQLite의 센서 직접 수집 기록과 청주 ASOS 131의 같은 시각 기온을 연결해 센서별 다중 선형회귀를 학습합니다. 입력은 `temp`(센서 시간 평균 기온), `hour_sin`, `hour_cos`(KST 시각), `temp_diff`(직전 1시간 대비 기온 변화)입니다. 1분 평균을 1시간 평균으로 집계하고, 직전 시간이 빠진 경우 해당 표본을 제외합니다. `--split`을 생략하면 종료일 직전 7일을 테스트에 사용하며, 날짜 범위의 마지막 시각은 제외합니다. 출력에는 MAE와 RMSE, 보정 전 오차가 포함됩니다.
- 기본 `server/calibration.json`에는 첨부된 센서 14번 자료와 ASOS CSV로 학습한 모델이 들어 있습니다. 다시 학습한 모델을 쓰려면 `settings.local.json`에 `"calibration_file": "data/calibration.json"`을 설정하세요. 모델이나 입력이 부족한 경우 기존 실측 이동평균을 사용합니다. 운영 중에는 현재 시간대의 누적 평균을 사용하므로 완결된 시간 단위로 계산한 테스트 오차와 실시간 오차는 달라질 수 있습니다. ASOS 관측소 기준의 평가이며 캠퍼스 현장에서 기준 온도계로 측정한 오차는 별도 검증이 필요합니다.
- 보행 시간은 같은 송신자의 10분 이내 연속 모바일 기록을 사용합니다. 같은 간선 또는 한 정점에서 만나는 간선의 경우 센서 사이 길이로 환산하고, 최근 24시간의 최신 관측 20건으로 중앙값을 구합니다. 실측이 없으면 간선 길이 ÷ 1.3 m/s를 사용합니다. 첨부 자료에서는 보행시간 정확도 검증에 필요한 모바일 통과 기록을 확보하지 못했습니다. 센서 모델이 확인되면 로컬 설정의 `co2_types`에 센서별 `CO2` 또는 `eCO2`를 지정합니다.
- `온도`·`온도 + CO₂` 기준에서는 최단·쾌적 경로를 항상 둘 다 돌려줍니다. `comparison`에는 `same_route`(두 경로가 같은 길인지), `within_time_limit`(쾌적 경로의 추가 시간이 5분 또는 최단 시간의 30% 중 큰 값 이내인지), `recommended`(먼저 보여 줄 경로: 허용 시간 안이면 `comfortable`, 넘으면 `shortest`)가 들어 있습니다. 쾌적 경로가 최단 경로와 같으면 응답 `message`에 이유(경로 주변 센서 없음 / 모든 구간이 같은 쾌적도 등급 / 더 쾌적한 우회 경로 없음)를, 허용 시간을 넘으면 그 사실을 담습니다. 앱은 이를 쉬운 말로 바꿔 추천 이유 창 위쪽에 보여 주고, 원문은 창 아래쪽 자세한 수치에 `서버 판단`으로 남깁니다.
- 서버가 켜져 있는 동안 KST 날짜 기준으로 경향 집계와 로컬 DB·그래프·보정 모델 백업을 하루 한 번 실행합니다. 기상청 실시간 API는 인증키를 설정한 뒤 별도로 접속을 검증해야 합니다.
- 공용 API의 등록 좌표가 없거나 서로 충돌하면 해당 센서를 구간 비용에 연결하지 않습니다. API v4에서 팀별 업로드의 위치가 휴대폰 GPS로 정의되어 있으므로 해당 좌표를 쓰지 않습니다.

지도 데이터 © OpenStreetMap contributors, ODbL. 캠퍼스 경계는 OSM relation 6705106이며 보행 그래프는 경계의 사각 범위에서 받았습니다. 출발·도착은 경계 내부에서 선택합니다. 내려받은 그래프에는 정점 2,559개, 간선 2,820개와 연결 성분 10개가 있습니다. 경로는 실제 연결된 보행 간선에서 검색하므로 사각 범위 내 캠퍼스 경계 밖을 통과할 수 있습니다. 경계 밖 구간 통행 정책을 별도로 요구하는 경우 그래프를 더 제한해야 합니다.

- [OpenStreetMap 개신캠퍼스 경계](https://www.openstreetmap.org/relation/6705106)
- [OpenStreetMap 저작권 및 라이선스](https://www.openstreetmap.org/copyright)
- [기상청 ASOS 관측 자료](https://data.kma.go.kr/data/grnd/selectAsosRltmList.do)



- [기상청 API허브 ASOS 시간자료](https://apihub.kma.go.kr/apiList.do?apiSeq=2)

## 보정 학습 데이터

- [통합 센서 데이터 `merged` 다운로드](https://drive.google.com/drive/folders/1q4JN7rCgz0ohh1wnfLOYFzRiWdNcIXFD?usp=drive_link)


