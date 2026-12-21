// Keep every field mounted while switching sections of a single edit form.
(() => {
    const workspaces = [];
    for (const nav of document.querySelectorAll('[data-workspace]')) {
        const panels = Array.from(nav.parentElement.querySelectorAll('[data-panel]'))
            .filter(p => p.dataset.panel === nav.dataset.workspace);
        if (!panels.length) continue;
        const tabs = panels.map(panel => {
            const link = document.createElement('a');
            link.href = '#' + panel.id;
            link.textContent = panel.dataset.label;
            link.setAttribute('aria-controls', panel.id);
            nav.append(link);
            return link;
        });
        function show(panel) {
            panels.forEach((p, i) => {
                p.hidden = p !== panel;
                if (p === panel) tabs[i].setAttribute('aria-current', 'location');
                else tabs[i].removeAttribute('aria-current');
            });
            const current = tabs[panels.indexOf(panel)];
            nav.scrollLeft = current.offsetLeft - (nav.clientWidth - current.offsetWidth) / 2;
        }
        tabs.forEach((link, i) => link.addEventListener('click', event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            history.pushState(null, '', link.hash);
            show(panels[i]);
        }));
        workspaces.push({panels, show});
    }
    function restore() {
        const target = document.getElementById(location.hash.slice(1));
        for (const {panels, show} of workspaces) {
            show(panels.find(p => p.contains(target)) || panels.find(p => p.hasAttribute('data-initial')) || panels[0]);
        }
    }
    for (const link of document.querySelectorAll('.ops-links a[href^="#"]')) {
        link.addEventListener('click', () => {
            const panel = document.getElementById(link.hash.slice(1));
            const workspace = workspaces.find(w => w.panels.includes(panel));
            if (workspace) workspace.show(panel);
        });
    }
    restore();
    window.addEventListener('hashchange', restore);
    document.addEventListener('invalid', event => {
        const first = event.target.form?.querySelector(':invalid');
        if (first !== event.target) return;
        for (const {panels, show} of workspaces) {
            const panel = panels.find(p => p.contains(first));
            if (panel) show(panel);
        }
    }, true);

    for (const select of document.querySelectorAll('[data-case-picker]')) {
        const cases = select.closest('section').querySelectorAll('[data-case]');
        function switchCase() {
            cases.forEach(row => { row.hidden = row.dataset.case !== select.value; });
        }
        select.addEventListener('change', switchCase);
        switchCase();
    }
})();
