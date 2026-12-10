// 앱처럼 쓰기 (PWA) — 서비스 워커 등록 · '앱 설치' 버튼 · 오프라인 띠 · 아이폰 설치 안내.
// 캐시 규칙은 /sw.js 에 있다. 화면 코드(index.html)는 건드리지 않는다 — 이 파일만 빼면 예전 웹 그대로.
(() => {
  if(!('serviceWorker' in navigator)) return;

  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(e => console.warn('서비스 워커 등록 실패', e));
  });

  // ── 오프라인 띠 — 서비스 워커가 시세를 캐시로 대신 보여 줬을 때 ───────────────
  let bar = null;
  const fmt = d => {
    const t = new Date(d);
    if(isNaN(t)) return '';
    return t.toLocaleString('ko-KR', {timeZone: 'Asia/Seoul', month: 'long', day: 'numeric',
                                      hour: '2-digit', minute: '2-digit'});
  };
  function showOffline(date){
    if(!bar){
      bar = document.createElement('div');
      bar.className = 'offbar';
      bar.setAttribute('role', 'status');
      document.body.prepend(bar);
    }
    const when = fmt(date);
    // '다시 시도' 는 처음부터 둔다 — 와이파이는 붙어 있는데 서버만 늦은 경우엔 아래 online 이벤트가 오지 않는다
    setBar('<span>오프라인 — 저장해 둔 시세예요' + (when ? ` (${when}에 받음)` : '') + '</span>', '다시 시도');
  }
  function setBar(html, label){
    bar.innerHTML = html + `<button type="button">${label}</button>`;
    bar.querySelector('button').addEventListener('click', () => location.reload());
  }
  navigator.serviceWorker.addEventListener('message', e => {
    if(e.data && e.data.type === 'nongsdak-cached') showOffline(e.data.date);
  });
  window.addEventListener('online', () => {
    if(!bar) return;
    setBar('<span>다시 연결됐어요</span>', '새 시세 보기');
  });

  // ── '앱 설치' 버튼 — 안드로이드 크롬 · 데스크톱 크롬 · 엣지 ─────────────────
  // 브라우저가 설치할 수 있다고 알려 줄 때(beforeinstallprompt)만 보인다. 이미 설치했으면 안 뜬다.
  let deferred = null;
  const btn = document.getElementById('installbtn');
  window.addEventListener('beforeinstallprompt', e => {
    e.preventDefault();
    deferred = e;
    if(btn) btn.hidden = false;
  });
  if(btn) btn.addEventListener('click', async () => {
    if(!deferred) return;
    deferred.prompt();
    await deferred.userChoice;
    deferred = null;
    btn.hidden = true;
  });
  window.addEventListener('appinstalled', () => { if(btn) btn.hidden = true; });

  // ── 아이폰 · 아이패드 사파리 — 설치 버튼이 없으니 한 번만 방법을 알려 준다 ─────────
  const KEY = 'nongsdaq-ios-hint';
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent) ||
              (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);   // 아이패드 데스크톱 모드
  let seen = true;
  try{ seen = !!localStorage.getItem(KEY); }catch(e){}
  if(ios && !navigator.standalone && !seen){
    window.addEventListener('load', () => {
      const tip = document.createElement('div');
      tip.className = 'ioshint';
      tip.setAttribute('role', 'note');
      tip.innerHTML = '<span>홈 화면에 앱처럼 두려면 사파리 아래 <b>공유</b> 버튼 → <b>홈 화면에 추가</b></span>' +
                      '<button type="button" aria-label="안내 닫기">닫기</button>';
      tip.querySelector('button').addEventListener('click', () => {
        tip.remove();
        try{ localStorage.setItem(KEY, '1'); }catch(e){}
      });
      document.body.append(tip);
    });
  }
})();
