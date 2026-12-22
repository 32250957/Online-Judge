(() => {
    const get = id => document.getElementById(id);
    const auto = get('st-auto'), reload = get('st-reload'), when = get('st-time');
    const results = get('st-results');
    let pending = false, timer, live = false;
    function schedule() {
        clearTimeout(timer);
        const active = results.querySelector('[data-live="1"]');
        if (!document.hidden && (live || active)) timer = setTimeout(refresh, active ? 4000 : 12000);
    }
    async function refresh(manual = false) {
        if (pending || document.hidden) return;
        if (!manual && (results.contains(document.activeElement) || !window.getSelection().isCollapsed)) return schedule();
        pending = true;
        results.setAttribute('aria-busy','true');
        try {
            // Render one permission-filtered page, including all 200 rows and pagination.
            const response = await fetch(location.href, {cache:'no-store', headers:{'X-GOJ-View':'rows'},
                signal:AbortSignal.timeout(12000)});
            if (response.redirected) { location.reload(); return; }
            if (!response.ok) throw Error();
            const next = new DOMParser().parseFromString(await response.text(),'text/html').getElementById('st-results');
            if (!next) throw Error();
            if (!manual && results.contains(document.activeElement)) return;
            results.replaceChildren(...next.childNodes);
            when.textContent = new Date().toLocaleTimeString('ko-KR',{hour12:false})+' 갱신';
        } catch {
            when.textContent='갱신 실패 · 다시 시도해 주세요';
        } finally {
            pending=false;
            results.removeAttribute('aria-busy');
            schedule();
        }
    }
    reload.hidden = auto.hidden = false;
    reload.onclick=()=>refresh(true);
    auto.onclick=()=>{
        live=!live;
        auto.setAttribute('aria-pressed',String(live));
        if (live) refresh(true); else schedule();
    };
    document.addEventListener('visibilitychange', schedule);
    schedule();
})();
