(() => {
    const oldTab = location.hash.slice(1);
    if (document.querySelector('[data-group-page]') && !location.search &&
        ['practice','contests','board','problemsets'].includes(oldTab)) {
        location.replace(location.pathname + '?tab=' + oldTab);
        return;
    }
    for (const nav of document.querySelectorAll('.g-tabs, .g-rail')) {
        const active = nav.querySelector('[aria-current]');
        if (active && nav.scrollWidth > nav.clientWidth) {
            nav.scrollLeft = active.offsetLeft - nav.offsetLeft - 20;
        }
    }

    const roster = document.querySelector('[data-roster]');
    if (!roster) return;
    const form = roster.querySelector('form');
    const rows = [...form.querySelectorAll('[data-member]')];
    const filters = [...roster.querySelectorAll('[data-field]')];
    const search = roster.querySelector('[type=search]');
    const all = form.querySelector('[data-all]');
    const password = form.querySelector('[data-password]');
    const selected = () => [...form.querySelectorAll('[name=member_ids]:checked')];

    function refresh() {
        const query = search.value.trim().toLowerCase();
        let count = 0, selectable = 0;
        for (const row of rows) {
            const { account, name, student } = row.dataset;
            row.hidden = ![account,name,student].join(' ').toLowerCase().includes(query) ||
                filters.some(f => f.value && Boolean(row.dataset[f.dataset.field]) !== (f.value === 'yes'));
            const box = row.querySelector('input');
            if (!row.hidden) count++;
            if (box && row.hidden) box.checked = false;
            if (box && !row.hidden) selectable++;
        }
        const checked = selected();
        all.disabled = !selectable;
        all.checked = selectable > 0 && checked.length === selectable;
        all.indeterminate = checked.length > 0 && !all.checked;
        form.querySelector('[data-count]').textContent = '검색 결과 ' + count + '명 · 선택 ' + checked.length + '명';
        form.querySelector('[data-empty]').hidden = count > 0;
        for (const button of form.querySelectorAll('[data-action]')) {
            button.disabled = !checked.length ||
                (button.dataset.action === 'reset' && checked.some(box => box.dataset.role !== 'member'));
        }
    }
    all.addEventListener('change', () => {
        for (const box of form.querySelectorAll('tr:not([hidden]) input')) box.checked = all.checked;
    });
    roster.addEventListener('change', refresh);
    search.addEventListener('input', refresh);
    password?.addEventListener('keydown', event => {
        if (event.key === 'Enter') event.preventDefault();
    });
    form.addEventListener('submit', event => {
        const action = event.submitter?.dataset.action;
        form.querySelector('[name=confirm_text]')?.remove();
        if (password) password.removeAttribute('name');
        const count = selected().length;
        if (count && action === 'role' && confirm('선택한 ' + count + '명의 역할을 변경할까요?')) return;
        if (count && action === 'remove' && confirmDanger(form, '탈퇴 처리하겠습니다', '선택한 ' + count + '명을 그룹에서 제거합니다.')) return;
        if (count && action === 'reset' && password) {
            if (!password.value) password.focus();
            else if (confirmDanger(form, '일괄 초기화하겠습니다', '선택한 ' + count + '명의 비밀번호를 초기화합니다.')) {
                password.name = 'new_password';
                return;
            }
        }
        event.preventDefault();
    });
    refresh();
})();
