(() => {
    const live=document.querySelector('[data-live-url]'), timer=document.getElementById('timer');
    const report=document.querySelector('[data-live-report]');
    const opts=()=>({cache:'no-store',signal:AbortSignal.timeout(12000)});
    async function notice() {
        if (document.hidden) return;
        const res=await fetch(live.dataset.liveUrl,opts());
        if (!res.ok || res.redirected) return;
        const data=await res.json();
        const text=live.querySelector('[data-announcement]'), status=live.querySelector('[data-stopped]');
        const paused=data.paused || data.problems.includes(live.dataset.task);
        const message=data.closed?'대회가 종료되었습니다.':paused?'일시적으로 제출이 중지되었습니다.':
            !live.dataset.task && data.problems.length?'제출 중지 · '+data.problems.join(', '):'';
        text.textContent=data.notice;
        text.hidden=!data.notice;
        status.textContent=message;
        status.hidden=!message;
        if (timer) {
            const period=document.querySelector('[data-contest-period]');
            if (period && data.period) period.textContent=data.period;
            if (data.start != null) timer.dataset.start=data.start;
            timer.dataset.end=data.end;
            timer.dataset.ended=data.closed?'1':'0';
        }
        const submit=document.querySelector('#code-form button[type=submit]');
        if (submit) submit.disabled=paused || data.closed;
    }
    async function refresh() {
        if (document.hidden) return;
        const response=await fetch(location.href,opts());
        if (!response.ok || response.redirected) return;
        const html=new DOMParser().parseFromString(await response.text(),'text/html');
        const next=html.querySelector('[data-live-report]');
        if (!next) { report.textContent='공개 설정이 변경되었습니다. 새로고침해 주세요.'; return; }
        const scroll=report.querySelector('.round-table')?.scrollLeft || 0;
        report.replaceChildren(...next.childNodes);
        const table=report.querySelector('.round-table');
        if (table) table.scrollLeft=scroll;
    }
    if (live && timer?.dataset.ended!=='1') {
        const update=()=>notice().catch(()=>{});
        update();
        setInterval(update,15000);
        document.addEventListener('visibilitychange',update);
    }
    if (report && timer?.dataset.ended!=='1') setInterval(()=>refresh().catch(()=>{}),30000);
})();
