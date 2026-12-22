(() => {
    const form=document.getElementById('reference-form');
    const output=document.getElementById('reference-result');
    const button=form.querySelector('button');
    async function send(url,options={}) {
        const res=await fetch(url,{...options,cache:'no-store',signal:AbortSignal.timeout(15000)});
        const data=await res.json().catch(()=>({}));
        if (!res.ok || res.redirected) throw Error(typeof data.detail==='string'?data.detail:'로그인 상태와 검증 기한을 확인해 주세요.');
        return data;
    }
    form.onsubmit=async event=>{
        event.preventDefault();
        if (button.disabled) return;
        button.disabled=true;
        output.textContent='검증 요청 중';
        try {
            const body=new URLSearchParams(new FormData(form));
            const {run_id}=await send(form.action,{method:'POST',body,
                headers:{'X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content}});
            while (run_id) {
                await new Promise(resolve=>setTimeout(resolve,2000));
                const data=await send('/api/code-runs/'+run_id);
                if (['QUEUED','RUNNING'].includes(data.status)) {
                    output.textContent=data.status==='QUEUED'?'채점 대기 중':'모범 답안 검증 중';
                    continue;
                }
                output.textContent=[data.status==='AC'?'AC · 모든 테스트 통과':data.status,
                    data.stderr,data.runtime_ms!=null?data.runtime_ms+' ms · '+data.memory_kb+' KB':''].filter(Boolean).join(' · ');
                break;
            }
        } catch(error) { output.textContent='검증 실패 · '+error.message; }
        finally { button.disabled=false; }
    };
})();
