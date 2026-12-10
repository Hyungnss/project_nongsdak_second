// 농스닥 서비스 워커 — 앱처럼 설치 · 인터넷이 끊겨도 마지막으로 본 시세 (docs/앱_계획.md 1단계).
//
// 서버가 /sw.js (루트)로 내보낸다 — /static/sw.js 로 두면 /static/ 아래 요청만 다룬다.
// __VERSION__ 은 서버가 APP_VERSION 으로 바꿔 넣는다 → 배포하면 이 파일이 바뀌어 새 워커가 깔리고 옛 캐시를 지운다.
//
// 규칙 (모두 '네트워크 먼저')
//   · 화면(/ · /static/*)  — 받으면 캐시에 넣고, 못 받으면 캐시.
//   · 시세(DATA)           — 같다. 다만 캐시로 대신했으면 화면에 알린다 (pwa.js 가 '오프라인' 띠를 띄운다).
//                            '캐시 먼저' 로 하지 않는 까닭: 17:30 새 시세가 나와도 어제 값을 먼저 보여 주게 된다.
//   · 그 밖(로그인 · 장바구니 · API 키 · 공개 API · 헬스 체크) — 손대지 않는다. 개인 데이터는 기기에 남기지 않는다.

const VERSION = '__VERSION__';
const CACHE = `nongsdak-${VERSION}`;
const SHELL = [
  '/',
  '/static/auth.css', '/static/cart.css', '/static/forecast.css', '/static/pwa.css',
  '/static/auth.js', '/static/cart.js', '/static/forecast.js', '/static/pwa.js',
  '/static/logo.png', '/static/favicon.png', '/static/icons/icon-192.png',
];
const DATA = ['/api/meta', '/api/products', '/api/briefing', '/api/detail', '/api/forecast'];
const DATA_MAX = 300;          // 품목 상세는 품종마다 따로 저장된다 — 오래된 것부터 지운다
const TIMEOUT_MS = 6000;       // 신호가 약해 오래 걸리면 기다리지 않고 캐시로

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    for(const k of await caches.keys()){
      if(k.startsWith('nongsdak-') && k !== CACHE) await caches.delete(k);
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if(req.method !== 'GET') return;
  const url = new URL(req.url);
  if(url.origin !== self.location.origin) return;
  if(req.mode === 'navigate' || SHELL.includes(url.pathname) || url.pathname.startsWith('/static/')){
    // 페이지 이동은 경로로만 저장한다 — /?market=wholesale 로 열어도 '/' 와 같은 화면이다
    e.respondWith(networkFirst(req, {key: req.mode === 'navigate' ? url.pathname : req}));
  }else if(DATA.includes(url.pathname)){
    e.respondWith(networkFirst(req, {key: req, data: true, clientId: e.clientId}));
  }
});

async function networkFirst(req, {key, data = false, clientId = null}){
  const cache = await caches.open(CACHE);
  let timer;
  // 페이지 이동 요청은 옵션(signal)을 붙여 다시 보낼 수 없다 (TypeError) → 중단 대신 시간 경주로 끊는다
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), TIMEOUT_MS); });
  try{
    const r = await Promise.race([fetch(req), late]);
    clearTimeout(timer);
    if(r.ok){
      await cache.put(key, r.clone());
      if(data) trim(cache);
    }
    return r;
  }catch(err){
    clearTimeout(timer);
    const hit = await cache.match(key);
    if(hit){
      if(data) tell(clientId, hit.headers.get('date'));
      return hit;
    }
    if(data){
      return new Response(JSON.stringify({detail: '인터넷에 연결되지 않았고, 저장해 둔 자료도 없어요'}),
        {status: 503, headers: {'Content-Type': 'application/json'}});
    }
    throw err;
  }
}

async function tell(clientId, date){
  const c = clientId && await self.clients.get(clientId);
  if(c) c.postMessage({type: 'nongsdak-cached', date});
}

async function trim(cache){
  const keys = (await cache.keys()).filter(k => DATA.includes(new URL(k.url).pathname));
  for(const k of keys.slice(0, Math.max(0, keys.length - DATA_MAX))) await cache.delete(k);
}
