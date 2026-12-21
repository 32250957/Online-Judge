(() => {
    const account = document.currentScript.dataset.account;
    const mark = '<!--goj-md-1-->';
    const fence = String.fromCharCode(96).repeat(3);
    const media = /data:image\/webp;base64,[A-Za-z0-9+/]+=*/g;
    const node = (tag, cls, text = '') => {
        const el = document.createElement(tag);
        el.className = cls;
        el.textContent = text;
        return el;
    };
    document.addEventListener('click', event => {
        const btn = event.target.closest('.md-reveal');
        if (!btn) return;
        const next = btn.nextElementSibling;
        next.hidden = !next.hidden;
        btn.textContent = next.hidden ? '스포일러 보기' : '숨기기';
    });
    if (!account) return;
    for (const area of document.querySelectorAll('textarea[data-write]')) {
        const form = area.form;
        const fields = form.querySelector('[data-question]');
        if (fields) {
            const select = form.elements.board_type;
            const update = () => {
                fields.hidden = Boolean(select && select.value !== 'question');
                fields.querySelectorAll('input').forEach(input => input.disabled = fields.hidden);
            };
            select?.addEventListener('change', update);
            update();
            const example = fields.querySelector('[data-example]');
            example.hidden = false;
            example.onclick = () => insert('**입력**\n' + fence + 'input\n', '\n' + fence +
                '\n\n**기대 출력**\n' + fence + 'output\n\n' + fence +
                '\n\n**실제 출력**\n' + fence + 'output\n\n' + fence, '', true);
        }
        const blocks = /^(notes|hints)_text$/.test(area.name);
        const statement = /description$/.test(area.name) && Boolean(form.elements.input_description);
        const key = ['goj:writing', account, location.pathname, form.getAttribute('action'), form.elements.submission_id ? area.name + ':' + form.elements.submission_id.value : area.name].join(':');
        const box = node('div', 'writer');
        const bar = node('div', 'write-actions');
        const panel = node('div', 'write-panes');
        const preview = node('div', 'write-output');
        const foot = node('div', 'write-actions write-foot');
        const status = node('small', '');
        status.setAttribute('role', 'status');
        preview.hidden = true;
        area.before(box);
        box.append(bar, panel, foot);
        panel.append(area, preview);
        foot.append(status);
        if (!area.labels?.length && !area.ariaLabel) area.setAttribute('aria-label', box.previousElementSibling?.textContent || '본문');
        const action = (parent, text, run, label = text) => {
            const btn = node('button', '', text);
            btn.type = 'button';
            btn.title = label;
            btn.setAttribute('aria-label', label);
            btn.addEventListener('click', run);
            parent.append(btn);
            return btn;
        };
        let markdown, timer, controller, saving = false, busy = false;
        const images = new Map();
        const original = area.value;
        function remember(data) {
            const name = 'goj-image-' + crypto.randomUUID();
            images.set(name, data);
            return name;
        }
        function read(source) {
            images.clear();
            markdown = !source || source.startsWith(mark);
            const plain = markdown ? source.replace(blocks ? /^<!--goj-md-1-->\r?\n/gm : /^<!--goj-md-1-->\r?\n/, '') : source;
            area.value = markdown ? plain.replace(media, remember) : plain;
            refresh();
        }
        function serialize() {
            let value = area.value.replace(/goj-image-[0-9a-f-]{36}/g, ref => images.get(ref) || ref);
            if (!markdown || !value.trim()) return value;
            const format = s => s.trim() ? mark + '\n' + s : s;
            return blocks ? value.split(/^[ \t]*---[ \t]*$/m).map(s => format(s.replace(/^\n/, ''))).join('---\n') : format(value);
        }
        function insert(left, right = '', sample = '', block = false) {
            markdown = true;
            const a = area.selectionStart, b = area.selectionEnd;
            const selected = area.value.slice(a,b) || sample;
            if (block && a) left = '\n\n' + left;
            area.setRangeText(left + selected + right + (block ? '\n' : ''), a, b, 'end');
            area.focus();
            area.setSelectionRange(a + left.length, a + left.length + selected.length);
            area.dispatchEvent(new Event('input', {bubbles:true}));
        }
        const mode = action(bar, '', () => { markdown = !markdown; refresh(); }, '일반 텍스트와 Markdown 전환');
        for (const [title, glyph, token] of [['굵게','B','**'],['기울임','I','*'],['취소선','S','~~'],['인라인 코드','<>',fence[0]],['수식','∑','$']]) {
            action(bar, glyph, () => insert(token, token, glyph === '∑' ? 'N \\le 10^5' : '텍스트'), title);
        }
        const menu = node('select', '');
        menu.setAttribute('aria-label', '블록 삽입');
        const options = {
            '블록 추가': [], '제목': ['## ', '', '제목'], '목록': ['- ', '', '항목\n- 항목'],
            '인용': ['> ', '', '인용문'], '스포일러': ['>! ', '', '풀이 보기'],
            '표': ['', '', '| 입력 | 출력 |\n| --- | --- |\n| 1 | 2 |'],
            '블록 수식': ['$$\n','\n$$','\\sum_{i=1}^N A_i'],
            '링크': ['[', '](https://)', '링크 이름'], '문제': ['#', '', '1000']
        };
        for (const lang of ['python','cpp','c','java','text']) options['코드 · ' + lang] = [fence + lang + '\n', '\n' + fence, ''];
        for (const label of Object.keys(options)) menu.append(new Option(label, label));
        menu.onchange = () => {
            if (menu.selectedIndex) insert(...options[menu.value], true);
            menu.selectedIndex = 0;
        };
        bar.append(menu);
        const file = node('input', '');
        file.type = 'file';
        file.accept = 'image/png,image/jpeg,image/webp';
        file.onchange = () => { attach(file.files[0]); file.value = ''; };
        action(bar, '이미지', () => file.click(), '이미지 삽입 · 붙여넣기 또는 끌어놓기도 가능');
        async function attach(blob) {
            if (busy || !blob) return;
            if (!file.accept.split(',').includes(blob.type) || blob.size > 8 * 1024 * 1024) {
                status.textContent = '8 MB 이하 PNG, JPEG, WebP를 사용하세요.';
                return;
            }
            busy = true;
            status.textContent = '이미지 준비 중';
            try {
                const bitmap = await createImageBitmap(blob);
                const canvas = document.createElement('canvas');
                const scale = Math.min(1, 1440 / Math.max(bitmap.width,bitmap.height));
                canvas.width = Math.max(1, Math.round(scale * bitmap.width));
                canvas.height = Math.max(1, Math.round(scale * bitmap.height));
                canvas.getContext('2d').drawImage(bitmap,0,0,canvas.width,canvas.height);
                bitmap.close();
                const data = canvas.toDataURL('image/webp', .85);
                if (!data.startsWith('data:image/webp;') || data.length > 400000) throw Error();
                area.selectionStart = area.selectionEnd;
                insert('![', '](' + remember(data) + ')', '이미지 설명', true);
                const end = area.value.indexOf(')', area.selectionEnd) + 1;
                area.setSelectionRange(end, end);
            } catch { status.textContent = '이미지를 줄이거나 다른 파일로 시도해 주세요.'; }
            finally { busy = false; }
        }
        for (const type of ['paste','drop','dragover']) area.addEventListener(type, e => {
            const transfer = e.clipboardData || e.dataTransfer;
            if (!transfer.types.includes('Files')) return;
            e.preventDefault();
            if (type !== 'dragover') attach(transfer.files[0]);
        });
        const toggle = action(bar, '미리보기', () => {
            preview.hidden = !preview.hidden;
            toggle.setAttribute('aria-pressed', String(!preview.hidden));
            refresh();
        });
        const expand = action(foot, '넓게 쓰기', () => {
            const active = box.classList.toggle('expanded');
            expand.textContent = active ? '원래 크기' : '넓게 쓰기';
            expand.setAttribute('aria-pressed', String(active));
            if (active) box.scrollIntoView({block:'center'});
            area.focus({preventScroll:true});
        });
        area.addEventListener('keydown', event => {
            if (!event.isComposing && (event.ctrlKey || event.metaKey) && ['b','i'].includes(event.key)) {
                event.preventDefault();
                const token = event.key === 'b' ? '**' : '*';
                insert(token,token,'텍스트');
            }
        });
        const save = action(foot, '임시 저장 켜기', () => {
            saving = !saving;
            save.textContent = saving ? '임시 저장 끄기' : '임시 저장 켜기';
            if (!saving) discard();
            refresh();
        }, '이 탭에만 자동 저장 · 2시간 이내 복원');
        const restore = action(foot, '복원', () => {
            const saved = draft();
            if (saved && (!area.value.trim() || serialize() === original)) read(saved.value);
            else status.textContent = '본문을 비운 후 복원할 수 있어요.';
        });
        function discard() {
            try { sessionStorage.removeItem(key); } catch {}
            restore.hidden = true;
        }
        function draft() {
            try {
                const d = JSON.parse(sessionStorage.getItem(key));
                if (d && d.until > Date.now()) return d;
            } catch {}
            discard();
        }
        restore.hidden = !draft();
        function refresh() {
            mode.textContent = markdown ? 'Markdown' : '일반 텍스트';
            const source = serialize();
            const tooLong = source.replace(/\r?\n/g, '\r\n').length > Math.min(800000, area.maxLength > 0 ? area.maxLength : 800000);
            const invalid = tooLong || (area.required && !area.value.trim());
            area.setCustomValidity(invalid && area.value ? '본문 길이와 이미지 용량을 확인하세요.' : '');
            status.textContent = tooLong ? '이미지나 본문을 줄여 주세요.' : area.value.length.toLocaleString() + '자';
            if (saving) {
                try {
                    if (source) {
                        sessionStorage.setItem(key,JSON.stringify({value:source,until:Date.now()+7200000}));
                        restore.hidden = false;
                        status.textContent += ' · 이 탭에 저장됨';
                    }
                } catch { status.textContent += ' · 저장 공간 부족'; }
            }
            clearTimeout(timer);
            controller?.abort();
            if (preview.hidden) return;
            if (invalid) {
                preview.textContent = '본문을 확인하세요.';
                return;
            }
            controller = new AbortController();
            const signal = controller.signal;
            timer = setTimeout(async () => {
                try {
                    const res = await fetch('/writing/preview', {
                        method:'POST', signal, redirect:'error',
                        headers:{'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content},
                        body:new URLSearchParams({source,blocks,statement})
                    });
                    if (!res.ok) throw Error();
                    const result = await res.text();
                    if (signal.aborted) return;
                    window.MathJax?.typesetClear?.([preview]);
                    preview.innerHTML = result;
                    await window.MathJax?.typesetPromise?.([preview]);
                } catch { if (!signal.aborted) preview.textContent = '미리보기를 불러오지 못했어요.'; }
            }, 320);
        }
        area.addEventListener('input', refresh);
        form.addEventListener('formdata', e => { if (!area.disabled) e.formData.set(area.name, serialize()); });
        form.addEventListener('submit', e => {
            if (busy) e.preventDefault();
            else if (saving && !e.defaultPrevented) discard();
        });
        read(area.value);
    }
})();
