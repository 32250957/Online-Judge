(() => {
    const byId = id => document.getElementById(id);
    const form = byId('code-form');
    const source = byId('source');
    const language = form.elements.language;
    const modes = {
        python: ['python', 'main.py', 'def main():\n    pass\n\nif __name__ == "__main__":\n    main()\n'],
        c: ['text/x-csrc', 'main.c', '#include <stdio.h>\n\nint main(void) {\n    \n    return 0;\n}\n'],
        cpp: ['text/x-c++src', 'main.cpp', '#include <iostream>\nusing namespace std;\n\nint main() {\n    ios::sync_with_stdio(false);\n    cin.tie(nullptr);\n    \n    return 0;\n}\n'],
        java: ['text/x-java', 'Main.java', 'import java.util.*;\n\npublic class Main {\n    public static void main(String[] args) {\n        \n    }\n}\n']
    };
    let editor;
    let revision = 0;
    const getCode = () => editor ? editor.getValue() : source.value;
    const bytes = str => new TextEncoder().encode(str).length;
    function validate() {
        const code = getCode();
        const message = !code.trim() ? '코드를 먼저 입력하세요.' : bytes(code) > 65536 ? '코드가 64 KiB를 초과합니다.' : '';
        byId('code-warning').textContent = message;
        if (message) (editor || source).focus();
        return !message;
    }
    form.addEventListener('submit', e => {
        if (!validate()) e.preventDefault();
    });
    function changed() {
        revision++;
        byId('code-warning').textContent = '';
        byId('starter').hidden = !editor || !!getCode().trim();
        if (byId('run-state')?.textContent && !byId('run').disabled) byId('run-state').textContent = '이전 실행 결과';
    }
    if (window.CodeMirror && modes[language.value]) {
        const CM = window.CodeMirror;
        const docs = new Map();
        let escape = false;
        editor = CM.fromTextArea(source, {
            theme:'goj', mode:modes[language.value][0], lineNumbers:true,
            matchBrackets:true, autoCloseBrackets:true, styleActiveLine:true,
            indentUnit:4, tabSize:4, screenReaderLabel:'소스 코드',
            extraKeys:{
                'Ctrl-/':'toggleComment', 'Cmd-/':'toggleComment',
                'Esc':() => { escape = true; },
                'Tab':cm => {
                    if (escape) { escape = false; return CM.Pass; }
                    cm.execCommand(cm.somethingSelected() ? 'indentMore' : 'insertSoftTab');
                },
                'Shift-Tab':'indentLess'
            }
        });
        source.required = false;
        byId('code-info').hidden = false;
        const status = () => {
            const pos = editor.getCursor();
            byId('cursor').textContent = (pos.line + 1) + '행 ' + (pos.ch + 1) + '열';
        };
        editor.on('cursorActivity', status);
        editor.on('blur', () => { escape = false; });
        editor.on('change', changed);
        editor.on('changes', cm => cm.save());
        const switchLanguage = () => {
            const lang = language.value;
            const [mode, filename] = modes[lang];
            if (!docs.has(lang)) docs.set(lang, new CM.Doc('', mode));
            if (docs.get(lang) !== editor.getDoc()) editor.swapDoc(docs.get(lang));
            byId('file-label').textContent = filename;
            editor.save();
            status();
            changed();
        };
        docs.set(language.value, editor.getDoc());
        switchLanguage();

        language.addEventListener('change', switchLanguage);
        window.GOJWorkspace?.(editor, form, language);
        byId('starter').addEventListener('click', () => {
            if (!getCode().trim()) editor.setValue(modes[language.value][2]);
            editor.focus();
        });
    } else {
        source.addEventListener('input', changed);
        language.addEventListener('change', changed);
    }
    if (!byId('try-code')) return;
    byId('try-code').hidden = false;
    const samples = Array.from(document.querySelectorAll('.example-row'), row =>
        Array.from(row.querySelectorAll('pre'), pre => pre.textContent));
    const sample = byId('sample'), stdin = byId('stdin'), state = byId('run-state');
    const run = byId('run'), stdout = byId('stdout'), stderr = byId('stderr');
    let custom = '';
    samples.forEach((_, i) => sample.add(new Option('예제 ' + (i + 1), String(i))));
    const selectInput = () => {
        stdin.value = sample.value === '' ? custom : samples[sample.value][0];
        byId('custom-output').hidden=sample.value!=='';
        byId('case-list').value='';
        byId('case-remove').disabled=true;
        byId('case-name').value='';

        changed();
    };
    if (samples.length) sample.value = '0';
    selectInput();
    sample.addEventListener('change', selectInput);
    const wanted=byId('case-output'), caseList=byId('case-list'), caseName=byId('case-name');
    const remove=byId('case-remove'), message=byId('case-info');
    const caseKey='goj-code:'+form.dataset.owner+':cases:'+
        ['problem_id','contest_id','practice_id'].map(key=>form.elements[key]?.value||'').join(':');
    let saved=[];
    function renderCases(index='') {
        caseList.replaceChildren(new Option('내 테스트 ('+saved.length+'/10)',''),
            ...saved.map((row,i)=>new Option(row.name,String(i))));
        caseList.value=index;
        remove.disabled=index==='';
    }
    try {
        const data=JSON.parse(sessionStorage.getItem(caseKey));
        if (data && Date.now()-data.at<=7200000 && Array.isArray(data.cases)) saved=data.cases;
    } catch {}
    renderCases();
    function persist(rows,index) {
        try {
            if (rows.length) sessionStorage.setItem(caseKey,JSON.stringify({at:Date.now(),cases:rows}));
            else sessionStorage.removeItem(caseKey);
            saved=rows;
            renderCases(index);
            message.textContent=index===''?'저장한 테스트를 삭제했어요.':'이 탭에 저장했어요. 마지막 변경 후 2시간까지 불러올 수 있어요.';
        } catch { message.textContent='저장 공간을 사용할 수 없어요.'; }
    }
    caseName.onkeydown=e=>{ if(e.key==='Enter') { e.preventDefault();byId('case-add').click(); } };
    caseList.onchange=()=>{
        remove.disabled=!caseList.value;
        const entry=saved[caseList.value];
        if (!entry) { caseName.value=''; return; }
        sample.value='';
        byId('custom-output').hidden=false;
        caseName.value=entry.name;
        custom=stdin.value=entry.input;
        wanted.value=entry.output;
        changed();
    };
    byId('case-add').onclick=()=>{
        const name=caseName.value.trim();
        if (!name) {message.textContent='저장할 테스트 이름을 입력하세요.';caseName.focus();return;}
        const output=sample.value===''?wanted.value:samples[sample.value][1];
        if (bytes(stdin.value)>16384 || bytes(output)>16384) {
            message.textContent='입력과 기대 출력은 각각 16 KiB까지 저장할 수 있어요.';return;
        }
        const rows=saved.slice();
        const index=rows.findIndex(row=>row.name===name);
        if (index!==-1 && String(index)!==caseList.value) {
            message.textContent='같은 이름이 있어요. 목록에서 해당 테스트를 선택해 수정하세요.';return;
        }
        if (index===-1 && rows.length>=10) {message.textContent='먼저 다른 테스트를 삭제해 주세요.';return;}
        const at=index===-1?rows.length:index;
        rows[at]={name,input:stdin.value,output};
        persist(rows,String(at));
    };
    remove.onclick=()=>{
        if (!caseList.value) return;
        persist(saved.filter((_,i)=>String(i)!==caseList.value),'');
        caseName.value='';
    };
    wanted.oninput=changed;
    stdin.addEventListener('input', () => {
        if (sample.value!=='') wanted.value=samples[sample.value][1];
        custom=stdin.value; sample.value=''; byId('custom-output').hidden=false; changed();
    });
    const labels = {OK:'실행 완료', CE:'컴파일 오류', RE:'실행 오류', TLE:'시간 초과', MLE:'메모리 초과', SE:'실행 환경 오류'};
    const tips = {
        CE:'컴파일 메시지의 첫 번째 오류부터 살펴보세요. 선택한 언어와 문법이 맞는지도 확인해 보세요.',
        RE:'입력 개수와 배열 인덱스 범위를 확인해 보세요. 입력을 줄여도 같은 오류가 나는지 실험해 보세요.',
        TLE:'반복문이 끝나는 조건을 확인하고, 입력 크기가 커질 때 반복 횟수가 어떻게 변하는지 세어 보세요.',
        MLE:'배열 크기와 재귀 깊이를 확인해 보세요. 이전 단계의 값을 모두 보관해야 할까요?'
    };
    const tip = byId('next-step');
    const normalize = s => s.replace(/\r\n?/g, '\n').split('\n').map(l => l.trimEnd()).join('\n').trimEnd();
    async function request(url, options = {}) {
        const res = await fetch(url, {...options, cache:'no-store', signal:AbortSignal.timeout(15000)});
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw Error(typeof data.detail === 'string' ? data.detail :
            res.status === 404 ? '실행이 만료되었습니다. 다시 실행해 주세요.' : '로그인 상태와 실행 권한을 확인해 주세요.');
        return data;
    }
    const batch=byId('batch-list'), all=byId('run-all'), metrics=byId('metrics');
    all.hidden = samples.length < 2;
    let stop=false, errorLine=null, nextRun=0;
    const cooldownKey='goj-code:'+form.dataset.owner+':cooldown';
    try {
        const last=JSON.parse(sessionStorage.getItem(cooldownKey))?.at;
        if (Number.isFinite(last) && last<=Date.now()) nextRun=last+5100;
    } catch {}
    const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
    function clearError() {
        if (errorLine) editor.removeLineClass(errorLine,'background','run-error');
        errorLine=null;
    }
    editor?.on('beforeChange',clearError);
    language.addEventListener('change',clearError);
    editor?.addKeyMap({'Ctrl-Enter':()=>run.click(),'Cmd-Enter':()=>run.click()});
    function highlight(node,text,line) {
        const lines=text.split(/\r\n?|\n/), mark=document.createElement('mark');
        mark.textContent=lines[line] || '␣';
        node.replaceChildren(lines.slice(0,line).join('\n')+(line?'\n':''),mark,
            lines.length>line+1?'\n'+lines.slice(line+1).join('\n'):'');
    }
    function display(data,expected,version,isCustom=false) {
        clearError();
        const compare=data.status==='OK' && expected!==undefined && !data.truncated;
        const match=compare && normalize(data.stdout)===normalize(expected);
        const verdict=compare ? (isCustom?'출력':'예제')+(match?' 일치':' 불일치') : labels[data.status];
        state.textContent=(revision!==version?'이전 실행 · ':'')+verdict;
        state.className=data.status==='OK' && (!compare || match)?'success':'failure';
        stdout.textContent=data.stdout||'(출력 없음)';
        stderr.textContent=data.stderr;
        stderr.hidden=!data.stderr;
        tip.textContent=tips[data.status]||'';
        byId('expected').hidden=true;
        if (compare && !match) {
            const actual=normalize(data.stdout).split('\n'), wanted=normalize(expected).split('\n');
            let i=0;
            while(i<Math.min(actual.length,wanted.length) && actual[i]===wanted[i]) i++;
            tip.textContent=(i+1)+'번째 줄부터 달라요. 출력 순서와 공백, 줄바꿈을 확인해 보세요.';
            byId('expected').hidden=false;
            highlight(stdout,data.stdout,i);
            highlight(byId('expected').querySelector('pre'),expected,i);
        }
        if (editor && version===revision && ['CE','RE'].includes(data.status)) {
            const hit=data.stderr.match(/\.(?:java|c|cpp|cc):(\d+)|\.py", line (\d+)/i);
            const line=hit && Number(hit[1]||hit[2]);
            if (line && line<=editor.lineCount()) {
                errorLine=editor.addLineClass(line-1,'background','run-error');
                const jump=document.createElement('button');
                jump.type='button'; jump.textContent=line+'행으로 이동';
                jump.onclick=()=>{ if (revision===version) { editor.setCursor(line-1,0); editor.focus(); } };
                tip.append(' ',jump);
            }
        }
        tip.hidden=!tip.textContent;
        metrics.textContent=data.runtime_ms+' ms · '+data.memory_kb.toLocaleString()+' KB · '+
            (data.truncated?'긴 출력을 일부만 표시합니다. ':'')+'정식 채점 결과에는 반영되지 않습니다.';
        return verdict;
    }
    async function execute(body,input) {
        if (bytes(input)>16384) throw Error('입력 제한은 16 KiB입니다.');
        body.set('stdin',input);
        const {run_id}=await request('/api/code-runs',{method:'POST',body,
            headers:{'X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content}});
        if (!run_id) throw Error('다시 로그인해 주세요.');
        nextRun=Date.now()+5100;
        try {sessionStorage.setItem(cooldownKey,JSON.stringify({at:Date.now()}));} catch {}
        const deadline=Date.now()+215000;
        while(Date.now()<deadline) {
            await wait(1000);
            const data=await request('/api/code-runs/'+run_id);
            if (['QUEUED','RUNNING'].includes(data.status)) {
                state.textContent=data.status==='QUEUED'?'채점 서버 대기 중':'실행 중';
                continue;
            }
            if (!labels[data.status]) throw Error('실행 결과를 확인할 수 없습니다.');
            return data;
        }
        throw Error('실행 시간이 만료되었습니다.');
    }
    async function start(multiple) {
        if (!validate() || run.disabled) return;
        const isCustom=!multiple && sample.value==='';
        const cases=multiple?samples:[[stdin.value,isCustom?(wanted.value||undefined):samples[sample.value][1]]];
        const version=revision;
        editor?.save();
        const body=new URLSearchParams(new FormData(form));
        stop=false;
        batch.replaceChildren();
        batch.hidden=!multiple;
        all.textContent=multiple?'다음 실행 중지':'모든 예제 실행';
        all.disabled=!multiple;
        run.disabled=true;
        byId('expected').hidden=stderr.hidden=tip.hidden=true;
        stdout.textContent=stderr.textContent=metrics.textContent='';
        state.className='';
        clearError();
        try {
            for (const [i,[input,expected]] of cases.entries()) {
                state.textContent=Date.now()<nextRun?'실행 간격 대기 중':'실행 요청 중';
                while(!stop && Date.now()<nextRun) await wait(150);
                if (stop) break;
                const data=await execute(body,input);
                const verdict=display(data,expected,version,isCustom);
                if (!multiple) break;
                const button=document.createElement('button');
                button.type='button'; button.className='btn '+state.className;
                button.textContent='예제 '+(i+1)+' · '+verdict;
                button.onclick=()=>{
                    sample.value=String(i); selectInput();
                    display(data,expected,version);
                };
                batch.append(button);
                if (stop || ['CE','SE'].includes(data.status)) break;
            }
            if (stop) state.textContent='다음 실행을 중지했어요.';
        } catch(error) {
            state.textContent='실행 실패';
            state.className='failure';
            stdout.textContent=error.message;
            byId('expected').hidden=stderr.hidden=tip.hidden=true;
        } finally {
            run.disabled=all.disabled=false;
            all.textContent='모든 예제 실행';
        }
    }
    run.onclick=()=>start(false);
    all.onclick=()=>{ if (run.disabled) stop=true; else start(true); };
})();
