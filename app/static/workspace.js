// Compare complete lines. Bound the edit matrix so very large submissions stay responsive.
function lineChanges(before, after) {
    const a = before.split('\n'), b = after.split('\n'), out = [];
    let i = 0, j = 0;
    while (i < a.length && a[i] === b[j]) { out.push([' ', a[i++]]); j++; }
    let m = a.length, n = b.length;
    while (m > i && n > j && a[m-1] === b[n-1]) { m--; n--; }
    if ((m-i+1)*(n-j+1) <= 400000 && m-i <= 3000) {
        const start = i, col = j;
        const dp = Array.from({length:m-i+1},()=>new Uint16Array(n-col+1));
        for (let r=m-1; r>=start; r--) for (let c=n-1; c>=col; c--) {
            const x=r-start, y=c-col;
            dp[x][y] = a[r]===b[c] ? dp[x+1][y+1]+1 : Math.max(dp[x+1][y],dp[x][y+1]);
        }
        while (i<m && j<n) {
            if (a[i]===b[j]) { out.push([' ',a[i++]]); j++; }
            else if (dp[i-start+1][j-col]>=dp[i-start][j-col+1]) out.push(['-',a[i++]]);
            else out.push(['+',b[j++]]);
        }
    }
    while (i<m) out.push(['-',a[i++]]);
    while (j<n) out.push(['+',b[j++]]);
    while (i<a.length) out.push([' ',a[i++]]);
    return out;
}
if (typeof module !== 'undefined') module.exports = {lineChanges};
else window.GOJWorkspace = (cm, form, language) => {
    const el = id => document.getElementById(id);
    const work = el('workbench'), resize = el('pane-size'), toggle = el('pane-toggle');
    el('editor-tools').hidden = false;
    if (cm.showHint && window.GOJCompletion) window.GOJCompletion.attach(cm,()=>language.value,el('complete'));
    else el('complete').parentNode.hidden = true;
    const split = on => {
        work.classList.toggle('dual',on);
        resize.hidden = !on;
        toggle.textContent = on ? '세로 보기' : '분할 보기';
        toggle.setAttribute('aria-pressed',String(on));
        cm.refresh();
    };
    const wide = matchMedia('(min-width: 1100px)');
    wide.addEventListener('change',()=>split(false));
    toggle.onclick = () => {
        split(!work.classList.contains('dual'));
        (work.classList.contains('dual') ? work : el('submit')).scrollIntoView({block:'start'});
    };
    resize.oninput = () => { work.style.setProperty('--left',resize.value+'%'); cm.refresh(); };
    el('font-size').onchange = e => { cm.getWrapperElement().style.fontSize=e.target.value+'px'; cm.refresh(); };
    el('indent-size').onchange = e => {
        cm.setOption('indentUnit',Number(e.target.value));
        cm.setOption('tabSize',Number(e.target.value));
    };
    if (form.dataset.exam === '1') return;
    const snippets = {
        python: [['반복문','for i in range(n):\n\tpass'],['정수 여러 개','a = list(map(int, input().split()))'],['함수','def solve():\n\tpass']],
        c: [['반복문','for (int i = 0; i < n; ++i) {\n\t\n}'],['정수 입력','int n;\nscanf("%d", &n);'],['조건문','if (condition) {\n\t\n}']],
        cpp: [['반복문','for (int i = 0; i < n; ++i) {\n\t\n}'],['벡터 입력','std::vector<int> a(n);\nfor (int &x : a) std::cin >> x;'],['정렬','std::sort(a.begin(), a.end());']],
        java: [['반복문','for (int i = 0; i < n; ++i) {\n\t\n}'],['정수 입력','java.util.Scanner sc = new java.util.Scanner(System.in);\nint n = sc.nextInt();'],['출력','System.out.println(answer);']]
    };
    const picker=el('insert-snippet');
    function fillPicker() {
        picker.replaceChildren(new Option('코드 조각 삽입',''),
            ...snippets[language.value].map(([title],i)=>new Option(title,String(i))));
    }
    fillPicker();
    language.addEventListener('change',fillPicker);
    picker.onchange=()=>{
        if (!picker.value) return;
        const pos=cm.getCursor('to');
        const indent=cm.getLine(pos.line).slice(0,pos.ch).match(/^\s*/)[0];
        const text=snippets[language.value][picker.value][1]
            .replaceAll('\t',' '.repeat(cm.getOption('indentUnit'))).replaceAll('\n','\n'+indent);
        cm.setCursor(pos);
        cm.replaceRange(text,pos);
        picker.value='';
        cm.focus();
    };
    const params = () => {
        const q = new URLSearchParams();
        for (const name of ['problem_id','language','contest_id','practice_id'])
            if (form.elements[name]) q.set(name,form.elements[name].value);
        return q;
    };
    const save = el('save-draft'), status = el('draft-status');
    const storageKey = () => 'goj-code:'+form.dataset.owner+':'+params();
    function store() {
        if (!save.checked) return;
        try {
            sessionStorage.setItem(storageKey(),JSON.stringify({code:cm.getValue(),at:Date.now()}));
            status.textContent = '저장됨 · 2시간 내 복원';
        } catch { save.checked=false; status.textContent='저장 공간을 사용할 수 없어요.'; }
    }
    function restore() {
        save.checked=false;
        status.textContent='';
        try {
            const draft = JSON.parse(sessionStorage.getItem(storageKey()));
            if (!draft) return;
            if (Date.now()-draft.at > 7200000) { sessionStorage.removeItem(storageKey()); return; }
            if (!cm.getValue() && draft.code) { cm.setValue(draft.code); cm.clearHistory(); }
            save.checked=true;
            status.textContent='임시 저장 사용 중';
        } catch { status.textContent='임시 저장본을 불러올 수 없어요.'; }
    }
    save.onchange = () => {
        if (save.checked) return store();
        try { sessionStorage.removeItem(storageKey()); status.textContent='저장본 삭제됨'; }
        catch { status.textContent='저장본 삭제 실패'; }
    };
    restore();
    const panel=el('history-view'), list=el('previous'), load=el('load-previous'), undo=el('undo-load');
    const label=el('diff-label'), diff=el('code-diff');
    let history=[], backup, requestId=0, timer;
    function compare() {
        if (panel.hidden || !history.length) return;
        const old=history[list.selectedIndex].code, current=cm.getValue();
        label.textContent=old===current ? '현재 코드와 같습니다.' : '− 이전 제출   + 현재 코드';
        const rows=lineChanges(old,current);
        const view=rows.slice(0,1500).map(([marker,text])=>{
            const node=document.createElement('span');
            node.className=marker==='+'?'added':marker==='-'?'removed':'';
            node.textContent=marker+' '+text+'\n';
            return node;
        });
        diff.replaceChildren(...view);
        if (rows.length>1500) diff.append('처음 1,500행까지만 표시합니다.');
    }
    list.onchange=compare;
    load.onclick=()=>{
        if (!history.length) return;
        backup=cm.getValue();
        cm.setValue(history[list.selectedIndex].code);
        undo.hidden=false;
        cm.focus();
    };
    undo.onclick=()=>{ cm.setValue(backup); undo.hidden=true; };
    cm.on('changes',()=>{
        store();
        clearTimeout(timer);
        if (!panel.hidden) timer=setTimeout(compare,200);
    });
    language.addEventListener('change',()=>{
        requestId++;
        history=[]; backup=null;
        panel.hidden=undo.hidden=true;
        diff.replaceChildren();
        restore();
    });
    el('history').onclick=async()=>{
        panel.hidden=!panel.hidden;
        const id=++requestId;
        if (panel.hidden) return;
        label.textContent='이전 제출을 불러오는 중…';
        history=[];
        list.hidden=load.hidden=true;
        diff.replaceChildren();
        try {
            const res=await fetch('/api/editor/history?'+params(),{cache:'no-store'});
            if (!res.ok) throw Error();
            const data=await res.json();
            if (id!==requestId) return;
            if (!data.length) {label.textContent='같은 문제와 언어로 제출한 기록이 없어요.';return;}
            history=data;
            list.replaceChildren(...data.map(row=>new Option('#'+row.id+' · '+row.result+' · '+row.time)));
            list.hidden=load.hidden=false;
            compare();
        } catch { if (id===requestId) label.textContent='이전 제출을 불러오지 못했어요.'; }
    };
};
