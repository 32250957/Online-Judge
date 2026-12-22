(() => {
    const line=document.getElementById('feedback-line');
    const code=document.querySelector('#review pre code');
    if (line && code) {
        // Preserve Pygments spans, including multi-line strings, without parsing source HTML.
        const rows=[];
        function nextRow() {
            const row=document.createElement('span');
            row.className='feedback-row';
            row.dataset.number=rows.length+1;
            rows.push(row);
        }
        nextRow();
        for (const node of code.childNodes) {
            node.textContent.split('\n').forEach((part,index)=>{
                if (index) nextRow();
                const token=node.cloneNode(false);
                token.textContent=part;
                rows.at(-1).append(token);
            });
        }
        code.replaceChildren(...rows.slice(0,Number(line.max)));
        let active;
        function select() {
            active?.classList.remove('marked');
            active=rows[line.valueAsNumber-1];
            active?.classList.add('marked');
        }
        code.onclick=e=>{
            const target=e.target.closest('.feedback-row');
            if (!target || !window.getSelection().isCollapsed) return;
            line.value=target===active?0:target.dataset.number;
            select();
        };
        line.oninput=select;
    }
    const button=document.getElementById('class-live');
    if (!button) return;
    const status=document.getElementById('class-sync');
    let timer, pending;
    async function refresh() {
        if (document.hidden || pending || document.activeElement.closest('#roster form')) return;
        pending=new AbortController();
        const timeout=setTimeout(()=>pending?.abort(),12000);
        try {
            const res=await fetch(location.href,{cache:'no-store',signal:pending.signal});
            if (!res.ok || res.redirected) throw Error();
            const doc=new DOMParser().parseFromString(await res.text(),'text/html');
            if (!doc.getElementById('roster') || !doc.getElementById('attempts')) throw Error();
            if (!timer) return;
            for (const id of ['roster','attempts']) {
                const region=document.getElementById(id);
                const scroll=region.querySelector('.g-scroll');
                const top=scroll?.scrollTop, left=scroll?.scrollLeft;
                region.replaceChildren(...doc.getElementById(id).childNodes);
                const table=region.querySelector('.g-scroll');
                if (table) { table.scrollTop=top; table.scrollLeft=left; }
            }
            status.textContent='10초마다 갱신 · '+new Date().toLocaleTimeString('ko-KR');
        } catch { if (timer) status.textContent='갱신 실패 · 연결과 로그인 상태를 확인하세요.'; }
        finally { clearTimeout(timeout); pending=null; }
    }
    button.onclick=()=>{
        if (timer) {
            clearInterval(timer);timer=null;pending?.abort();
            status.textContent='갱신 중지';
        } else { timer=setInterval(refresh,10000); refresh(); }
        button.setAttribute('aria-pressed',String(!!timer));
        button.textContent=timer?'실시간 수업 중지':'실시간 수업 시작';
    };
})();
