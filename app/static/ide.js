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
        changed();
    };
    if (samples.length) {
        sample.value = '0';
        selectInput();
    }
    sample.addEventListener('change', selectInput);
    stdin.addEventListener('input', () => { custom = stdin.value; sample.value = ''; changed(); });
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
    run.addEventListener('click', async () => {
        if (!validate()) return;
        if (bytes(stdin.value) > 16384) { state.textContent = '입력 제한은 16 KiB입니다.'; return; }
        const expected = sample.value !== '' ? samples[sample.value][1] : undefined;
        const version = revision;
        run.disabled = true;
        state.textContent = '실행 요청 중';
        state.className = '';
        byId('expected').hidden = stderr.hidden = tip.hidden = true;
        stdout.textContent = stderr.textContent = byId('metrics').textContent = '';
        try {
            editor?.save();
            const body = new URLSearchParams(new FormData(form));
            body.set('stdin', stdin.value);
            const {run_id} = await request('/api/code-runs', {method:'POST', body,
                headers:{'X-CSRF-Token':document.querySelector('meta[name=csrf-token]').content}});
            if (!run_id) throw Error('다시 로그인해 주세요.');
            const deadline = Date.now() + 215000;
            while (Date.now() < deadline) {
                await new Promise(r => setTimeout(r, 1000));
                const data = await request('/api/code-runs/' + run_id);
                if (['QUEUED','RUNNING'].includes(data.status)) {
                    state.textContent = data.status === 'QUEUED' ? '채점 서버 대기 중' : '실행 중';
                    continue;
                }
                if (!labels[data.status]) throw Error('실행 결과를 확인할 수 없습니다.');
                const compare = data.status === 'OK' && expected !== undefined && !data.truncated;
                const match = compare && normalize(data.stdout) === normalize(expected);
                state.textContent = (revision !== version ? '이전 실행 · ' : '') +
                    (compare ? (match ? '예제 일치' : '예제 불일치') : labels[data.status]);
                state.className = data.status === 'OK' && (!compare || match) ? 'success' : 'failure';
                stdout.textContent = data.stdout || '(출력 없음)';
                stderr.textContent = data.stderr;
                stderr.hidden = !data.stderr;
                tip.textContent = tips[data.status] || '';
                if (compare && !match) {
                    const actualLines = normalize(data.stdout).split('\n');
                    const wanted = normalize(expected).split('\n');
                    let index = 0;
                    while (index < actualLines.length && actualLines[index] === wanted[index]) index++;
                    tip.textContent = (index + 1) + '번째 줄부터 달라요. 출력 순서와 공백, 줄바꿈을 확인해 보세요.';
                    byId('expected').hidden = false;
                    byId('expected').querySelector('pre').textContent = expected || '(빈 출력)';
                }
                tip.hidden = !tip.textContent;
                byId('metrics').textContent = data.runtime_ms + ' ms · ' + data.memory_kb.toLocaleString() +
                    ' KB · ' + (data.truncated ? '긴 출력을 일부만 표시합니다. ' : '') + '정식 채점 결과에는 반영되지 않습니다.';
                return;
            }
            throw Error('실행 시간이 만료되었습니다.');
        } catch (error) {
            state.textContent = '실행 실패';
            state.className = 'failure';
            stdout.textContent = error.message;
        } finally { run.disabled = false; }
    });
})();
