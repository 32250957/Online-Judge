(() => {
    const script = document.currentScript;
    if (script.hasAttribute('data-preview')) return;
    // Remove stale code when signing out or changing accounts on a shared device.
    try {
        for (const key of Object.keys(sessionStorage)) {
            if (!key.startsWith('goj-code:')) continue;
            const owned = key.startsWith('goj-code:' + script.dataset.account + ':');
            let at;
            try { at = JSON.parse(sessionStorage.getItem(key))?.at; } catch {}
            if (!owned || !Number.isFinite(at) || Date.now() - at > 7200000) sessionStorage.removeItem(key);
        }
    } catch {}
    const root = document.documentElement;
    const $ = selector => document.querySelector(selector);
    const all = selector => Array.from(document.querySelectorAll(selector));
    function read(key) {
        try { return localStorage.getItem('goj:' + key); } catch { return null; }
    }
    function write(key, value) {
        try { localStorage.setItem('goj:' + key, value); }
        catch { return false; }
        return true;
    }
    for (const [selector, key] of [['.mode', 'light'], ['.fold', 'slim']]) {
        const control = $(selector);
        control.setAttribute('aria-pressed', root.classList.contains(key));
        control.onclick = () => {
            const on = root.classList.toggle(key);
            control.setAttribute('aria-pressed', on);
            write(key, on ? '1' : '0');
        };
    }
    const mobile = matchMedia('(max-width: 920px)');
    const sidebar = $('#goj-menu');
    const opener = $('header [data-menu]');
    function menu(open) {
        document.body.classList.toggle('open', open);
        opener.setAttribute('aria-expanded', open);
        sidebar.inert = mobile.matches && !open;
        $('header').inert = $('main').inert = open;
        const footer = $('.site-footer');
        if (footer) footer.inert = open;
        if (open) $('aside [data-menu]').focus();
    }
    menu(false);
    mobile.addEventListener('change', () => menu(false));
    all('[data-menu]').forEach(b => b.onclick = () => {
        menu(b === opener);
        if (b !== opener) opener.focus();
    });
    const search = $('#quick-search');
    $('.quick')?.addEventListener('click', () => search.showModal());
    all('.reveal').forEach(button => {
        const input = document.getElementById(button.getAttribute('aria-controls'));
        button.hidden = false;
        button.onclick = () => {
            const reveal = input.type === 'password';
            input.type = reveal ? 'text' : 'password';
            button.textContent = reveal ? '숨기기' : '보기';
            button.setAttribute('aria-pressed', String(reveal));
        };
    });
    const confirm = $('#password_confirm');
    if (confirm) {
        const password = $('#password');
        const validate = () => confirm.setCustomValidity(
            confirm.value && password.value !== confirm.value ? '비밀번호가 일치하지 않습니다.' : ''
        );
        [password, confirm].forEach(input => input.addEventListener('input', validate));
    }
    const account = $('.account');
    document.addEventListener('click', e => {
        if (account && !account.contains(e.target)) account.open = false;
        if (e.target === search) search.close();
    });
    document.addEventListener('keydown', e => {
        if (e.key === 'Escape') {
            if (account) account.open = false;
            if (document.body.classList.contains('open')) {
                menu(false);
                opener.focus();
            }
        }
        if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey || e.isComposing ||
            e.target.isContentEditable || e.target.closest('input:not([type=checkbox]),textarea,select,dialog,[role=textbox]') ||
            document.querySelector('dialog[open]') || document.body.classList.contains('open')) return;
        e.preventDefault();
        if (search) search.showModal();
        else $('#problem-list input[name=q]')?.focus();
    });
    $('[data-practice-link]')?.addEventListener('click', () => $('[data-tab="practice"]')?.click());
    all('button.copy').forEach(button => {
        button.onclick = async () => {
            const label = button.querySelector('span');
            const sample = button.parentElement.nextElementSibling;
            try {
                await navigator.clipboard.writeText(sample.textContent);
                label.textContent = '복사됨';
            } catch {
                const range = document.createRange();
                range.selectNodeContents(sample);
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
                label.textContent = '선택됨 · 직접 복사';
            }
            setTimeout(() => { label.textContent = '복사'; }, 2000);
        };
    });

    const order = $('form[data-order]');
    if (order) {
        const field = order.elements.ordered_problem_ids;
        field.hidden = true;
        function syncOrder() {
            const rows = all('[data-task]');
            field.value = rows.map(r => r.dataset.task).join(',');
            rows.forEach((r,i) => {
                r.querySelector('[data-shift="-1"]').disabled = i === 0;
                r.querySelector('[data-shift="1"]').disabled = i === rows.length - 1;
            });
        }
        order.addEventListener('click', event => {
            const button = event.target.closest('[data-shift]');
            if (!button) return;
            const row = button.closest('li');
            if (button.dataset.shift === '-1') row.previousElementSibling.before(row);
            else row.nextElementSibling.after(row);
            syncOrder();
            (button.disabled ? row.querySelector('button:not(:disabled)') : button)?.focus();
        });
        syncOrder();
    }
    const activeTab = $('.round-nav [aria-current]');
    if (activeTab) {
        const nav = activeTab.parentElement;
        nav.scrollLeft = activeTab.offsetLeft - nav.offsetLeft - (nav.clientWidth - activeTab.offsetWidth) / 2;
        const legacy = location.hash.slice(1);
        if (!location.search && ['problems','ranking','questions','editorials','add-problem'].includes(legacy)) {
            location.replace(location.pathname + (legacy === 'add-problem' ? '/manage' : '') + '?tab=' + legacy);
        }
    }
    const timer = $('#timer[data-start]');
    if (timer) {
        const { clock } = timer.dataset;
        const offset = Number(clock) - Date.now();
        const exam = $('#exam-time');
        const warning = $('#exam-alert');
        function tick() {
            const now = Date.now() + offset;
            if (timer.dataset.ended === '1' || now > Number(timer.dataset.end)) {
                timer.textContent = '대회 종료';
                if (exam) {
                    exam.textContent='시험 종료';
                    warning.textContent='제출이 마감됐어요.';
                }
                // A last-minute extension may arrive after the old deadline.
                if (timer.dataset.ended !== '1') setTimeout(tick, 1000);
                return;
            }
            const start = Number(timer.dataset.start);
            const before = now < start;
            const seconds = Math.floor(((before ? start : timer.dataset.end) - now) / 1000);
            const days = Math.floor(seconds / 86400);
            const hours = Math.floor(seconds / 3600) % 24;
            const minutes = Math.floor(seconds / 60) % 60;
            const duration = days
                ? `${days}일 ${hours}시간 ${minutes}분`
                : `${hours}시간 ${minutes}분 ${seconds % 60}초`;
            timer.textContent = (before ? '시작까지 ' : '종료까지 ') + duration;
            if (exam) {
                exam.textContent=timer.textContent;
                const threshold=[60,300,600].find(t=>seconds<=t);
                const alert=!before && threshold ? '마감까지 '+(threshold/60)+'분 이내입니다.' : '';
                if (alert!==warning.textContent) warning.textContent=alert;
            }
            setTimeout(tick, 1000);
        }
        tick();
    }

    const birthDate = $('#birth-date');
    const parts = $('.birth-parts');
    if (birthDate && parts) {
        // Keep a native, server-validated ISO date as the no-script fallback.
        const [year, month, day] = parts.querySelectorAll('input');
        const { min, max } = birthDate;
        const feedback = $('#age-feedback');
        if (birthDate.value && !year.value) {
            [year.value, month.value, day.value] = birthDate.value.split('-');
        }
        function checkAge() {
            const complete = year.value.length === 4 && month.value && day.value;
            const iso = [year.value, month.value.padStart(2, '0'), day.value.padStart(2, '0')].join('-');
            birthDate.value = complete ? iso : '';
            let message = '';
            if (complete && (!birthDate.value || iso < min || iso > parts.dataset.today)) {
                message = '1900년 1월 1일부터 오늘 사이의 올바른 날짜를 입력하세요.';
            } else if (complete && iso > max) {
                message = '만 14세 미만은 아래 법정대리인 가입 절차를 이용하세요.';
            }
            day.setCustomValidity(message);
            feedback.textContent = message;
            feedback.hidden = !message;
        }
        parts.addEventListener('input', checkAge);
        parts.addEventListener('change', checkAge);
        window.addEventListener('pageshow', checkAge);
        birthDate.required = false;
        birthDate.labels[0].hidden = true;
        birthDate.hidden = true;
        birthDate.removeAttribute('autocomplete');
        birthDate.removeAttribute('min');
        birthDate.removeAttribute('max');
        parts.hidden = parts.disabled = false;
        checkAge();
    }

    const currentPage = $('.admin-nav [aria-current]');
    if (currentPage) {
        const nav = currentPage.parentElement;
        nav.scrollLeft = currentPage.offsetLeft - nav.offsetLeft - (nav.clientWidth - currentPage.offsetWidth) / 2;
    }
    const banner = $('[data-banner-editor]');
    if (banner) {
        const mode = $('#banner-mode');
        const upload = $('#banner-image');
        const preview = $('.banner-preview');
        const image = preview.querySelector('img');
        const title = banner.closest('form').querySelector('[name=title]');
        let url;
        function showBanner() {
            if (url) URL.revokeObjectURL(url);
            url = null;
            const custom = mode.value === 'custom';
            $('[data-upload-box]').hidden = !custom;
            if (!custom) upload.value = '';
            upload.required = custom && !image.dataset.current;
            upload.setCustomValidity('');
            const file = upload.files[0];
            if (file && file.size > Number(banner.dataset.limit)) {
                upload.setCustomValidity('업로드할 수 있는 크기를 초과했습니다.');
                upload.reportValidity();
            } else if (file) {
                url = URL.createObjectURL(file);
            }
            const winter = mode.value === 'winter' || (mode.value === 'auto' &&
                !banner.hasAttribute('data-exam') && /christmas|크리스마스|겨울/i.test(
                    title?.value ?? preview.querySelector('b').textContent
                ));
            const src = custom ? url || image.dataset.current : winter ? '/static/winter.svg' : null;
            preview.hidden = !src;
            if (src) image.src = src;
            else image.removeAttribute('src');
        }
        image.onerror = () => {
            if (url && image.src === url) {
                preview.hidden = true;
                upload.setCustomValidity('이미지를 읽을 수 없습니다. 다른 파일을 선택해 주세요.');
                upload.reportValidity();
            }
        };
        mode.addEventListener('change', showBanner);
        upload.addEventListener('change', showBanner);
        title?.addEventListener('input', () => {
            preview.querySelector('b').textContent = title.value || '대회 제목';
            if (mode.value === 'auto') showBanner();
        });
        showBanner();
    }

    const list = $('#problem-list');
    const savedKey = 'saved:' + script.dataset.account;
    let saved = new Set();
    try { saved = new Set(JSON.parse(read(savedKey))); } catch {}
    function mark(button) {
        const on = saved.has(button.dataset.bookmark);
        button.classList.toggle('saved', on);
        button.setAttribute('aria-pressed', on);
        button.title = on ? '저장 취소' : '이 브라우저에 문제 저장';
        button.setAttribute('aria-label', button.title);
    }
    all('[data-bookmark]').forEach(button => {
        mark(button);
        button.onclick = () => {
            const id = button.dataset.bookmark;
            if (!saved.delete(id)) saved.add(id);
            if (!write(savedKey, JSON.stringify([...saved]))) {
                if (!saved.delete(id)) saved.add(id);
                alert('브라우저 저장 공간을 사용할 수 없습니다.');
                return;
            }
            mark(button);
            if (list) filterRows();
        };
    });
    const badge = $('.mail-count');
    if (badge) {
        const bell = badge.closest('a');
        const total = $('[data-mail-total]');
        const refresh = $('.mail-refresh');
        // Serialize changes to keep a slow poll from restoring an outdated count.
        let updates = Promise.resolve();
        function updateInbox(item) {
            updates = updates.then(async () => {
                if (item && !item.classList.contains('unread')) return;
                const warning = item?.querySelector('[role=alert]');
                if (warning) warning.hidden = true;
                try {
                    const url = item ? '/messages/' + item.dataset.message + '/read' : '/api/messages/unread';
                    const options = item ? {
                        method: 'POST', headers: {'X-CSRF-Token': $('meta[name="csrf-token"]').content}
                    } : {};
                    const response = await fetch(url, {...options, cache:'no-store', signal:AbortSignal.timeout(10000)});
                    if (!response.ok) throw new Error('Inbox unavailable');
                    const {unread} = await response.json();
                    if (!Number.isInteger(unread)) throw new Error('Unexpected inbox response');
                    if (refresh && unread > Number(badge.dataset.unread)) refresh.hidden = false;
                    badge.dataset.unread = unread;
                    badge.textContent = unread > 99 ? '99+' : unread;
                    badge.hidden = !unread;
                    bell.setAttribute('aria-label', '메시지함' + (unread ? ', 안 읽은 메시지 ' + unread + '개' : ''));
                    if (total) {
                        total.textContent = unread;
                        if (!unread) $('.mailbox form').hidden = true;
                    }
                    item?.classList.remove('unread');
                } catch {
                    if (warning) warning.hidden = false;
                }
            });
        }
        all('.mail-item.unread').forEach(item => item.addEventListener('toggle', () => {
            if (item.open) updateInbox(item);
        }));
        const refreshBadge = () => { if (!document.hidden) updateInbox(); };
        document.addEventListener('visibilitychange', refreshBadge);
        window.addEventListener('pageshow', e => { if (e.persisted) refreshBadge(); });
        setInterval(refreshBadge, 30000);
    }

    if (!list) return;
    const rows = all('tr[data-pid]');
    const tabs = all('[data-view]');
    const form = list.querySelector('form');
    const level = form.elements.level;
    const view = form.elements.view;
    const tags = $('[data-tags]');
    const params = new URLSearchParams(location.search);
    const random = $('[data-random]');
    view.value = tabs.find(t => t.dataset.view === params.get('view'))?.dataset.view || '';
    level.value = params.get('level') || '';
    if (level.selectedIndex < 0) level.selectedIndex = 0;
    tags.checked = read('tags') === '1';
    tags.onchange = () => { write('tags', tags.checked ? '1' : '0'); filterRows(); };
    level.onchange = () => filterRows(true);
    tabs.forEach(tab => tab.onclick = () => { view.value = tab.dataset.view; filterRows(true); });
    function choices() {
        return rows.filter(r => !r.hidden && r.dataset.ready === '1');
    }
    random.onclick = () => {
        const pool = choices();
        if (pool.length) pool[Math.floor(Math.random() * pool.length)].querySelector('a').click();
    };
    function filterRows(updateUrl = false) {
        tabs.forEach(tab => {
            const selected = view.value === tab.dataset.view;
            tab.classList.toggle('sel', selected);
            tab.setAttribute('aria-pressed', selected);
        });
        all('[data-tag]').forEach(el => { el.hidden = !tags.checked; });
        rows.forEach(row => {
            const data = row.dataset;
            const match = !view.value || view.value === data.state ||
                (view.value === 'saved' && saved.has(data.pid)) ||
                (view.value === 'unsolved' && data.state !== 'solved');
            row.hidden = !match || (level.value && level.value !== data.level);
        });
        $('[data-empty]').hidden = rows.some(r => !r.hidden);
        random.disabled = choices().length === 0;
        if (updateUrl) {
            const url = new URL(location.href);
            for (const field of [level, view]) {
                if (field.value) url.searchParams.set(field.name, field.value);
                else url.searchParams.delete(field.name);
            }
            history.replaceState(null, '', url);
        }
    }
    filterRows();
})();
