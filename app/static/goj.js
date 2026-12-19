(() => {
    const script = document.currentScript;
    if (script.hasAttribute('data-preview')) return;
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
        if (open) $('aside [data-menu]').focus();
    }
    menu(false);
    mobile.addEventListener('change', () => menu(false));
    all('[data-menu]').forEach(b => b.onclick = () => {
        menu(b === opener);
        if (b !== opener) opener.focus();
    });
    const search = $('#quick-search');
    $('.quick').onclick = () => search.showModal();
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
            e.target.isContentEditable || e.target.closest('input,textarea,select,dialog,[role=textbox]') ||
            document.querySelector('dialog[open]') || document.body.classList.contains('open')) return;
        e.preventDefault();
        search.showModal();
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
