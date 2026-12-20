(function activeVisitorHeartbeat() {
    const online = document.querySelector('[data-online-users]');
    if (!online) return;

    function formatNumber(value) {
        return Number(value || 0).toLocaleString('ko-KR');
    }

    async function sendHeartbeat() {
        try {
            const response = await fetch('/api/active-heartbeat', { cache: 'no-store' });
            if (!response.ok) return;
            const data = await response.json();
            if (typeof data.online_user_count !== 'undefined') {
                online.textContent = formatNumber(data.online_user_count);
            }
        } catch (error) {
            // 온라인 카운트는 표시 보조 기능이므로 실패해도 화면을 유지한다.
        }
    }

    sendHeartbeat();
    window.setInterval(sendHeartbeat, 30000);
})();

(function frontStatusPolling() {
    const queueCard = document.getElementById('front-queue-card');
    if (!queueCard) return;
    const workerOnly = queueCard.hasAttribute?.('data-worker-only');

    const normalCount = document.querySelector('[data-normal-count]');
    const rejudgeCount = document.querySelector('[data-rejudge-count]');
    const waitingCount = document.querySelector('[data-waiting-count]');
    const normalBar = document.querySelector('[data-normal-bar]');
    const rejudgeBar = document.querySelector('[data-rejudge-bar]');
    const waitingBar = document.querySelector('[data-waiting-bar]');
    const health = document.querySelector('[data-queue-health]');
    const contestTitle = document.querySelector('[data-active-contest-title]');

    function setWidth(el, value) {
        if (!el) return;
        const width = Math.max(0, Math.min(100, Number(value || 0)));
        el.style.width = width + '%';
    }

    const workerPill = document.querySelector('[data-worker-status]');
    const workerLabel = document.querySelector('[data-worker-label]');
    const workerCounts = document.querySelectorAll('[data-worker-count]');

    function showWorkers(count) {
        const known = Number.isInteger(count) && count >= 0;
        workerCounts.forEach(el => {
            el.textContent = known ? count + '개' : '—';
            if (el.matches?.('.ops-health dd')) {
                el.classList.toggle('online', known && count > 0);
                el.classList.toggle('alert', !known || count === 0);
            }
        });
        workerPill?.classList.toggle('worker-offline', !known || !count);
        if (workerLabel) workerLabel.textContent = !known ? '워커 상태 확인 불가'
            : count ? '채점 워커 ' + count + '개 활성' : '채점 워커 응답 없음';
    }

    async function refreshFrontStatus() {
        try {
            if (document.hidden) return;
            const response = await fetch(workerOnly ? '/api/worker-count' : '/api/front-status', { cache: 'no-store', signal: AbortSignal.timeout(8000) });
            if (!response.ok) return showWorkers(null);
            const data = await response.json();
            const queue = data.queue || {};
            showWorkers(queue.active_workers);
            if (workerOnly) return;
            const normal = queue.normal || {};
            const rejudge = queue.rejudge || {};
            const waiting = queue.waiting || {};

            if (normalCount) normalCount.textContent = `실행 ${normal.running || 0} · 대기 ${normal.queued || 0}`;
            if (rejudgeCount) rejudgeCount.textContent = `실행 ${rejudge.running || 0} · 대기 ${rejudge.queued || 0}`;
            if (waitingCount) waitingCount.textContent = `${waiting.count || 0}개`;
            setWidth(normalBar, normal.width);
            setWidth(rejudgeBar, rejudge.width);
            setWidth(waitingBar, waiting.width);
            if (health) health.textContent = queue.healthy ? '정상' : '확인 필요';
            if (contestTitle && data.contest) contestTitle.textContent = data.contest.title;
        } catch (error) {
            showWorkers(null);
        }
    }

    refreshFrontStatus();
    window.setInterval(refreshFrontStatus, workerOnly ? 30000 : 10000);
})();

(function homeStatusPolling() {
    const root = document.querySelector('[data-home-status-counts]');
    if (!root) return;

    const judgeable = document.querySelector('[data-judgeable-problems]');
    const today = document.querySelector('[data-today-submissions]');
    const online = document.querySelector('[data-online-users]');
    const logBox = document.querySelector('[data-live-submission-log]');

    function formatNumber(value) {
        return Number(value || 0).toLocaleString('ko-KR');
    }

    function escapeHtml(value) {
        return String(value || '')
            .replaceAll('&', '&amp;')
            .replaceAll('<', '&lt;')
            .replaceAll('>', '&gt;')
            .replaceAll('"', '&quot;')
            .replaceAll("'", '&#039;');
    }

    let previousLogs;
    function renderLogs(logs) {
        if (!logBox || !Array.isArray(logs)) return;
        const signature = JSON.stringify(logs);
        if (previousLogs === signature) return;
        previousLogs = signature;
        window.MathJax?.typesetClear?.([logBox]);
        if (logs.length === 0) {
            logBox.innerHTML = '<tr><td colspan="6" class="empty">아직 제출이 없습니다.</td></tr>';
            return;
        }
        logBox.innerHTML = logs.map(function(log) {
            const profile = log.user_profile_url
                ? '<a class="strong" href="' + escapeHtml(log.user_profile_url) + '">' + escapeHtml(log.username) + '</a>'
                : escapeHtml(log.username);
            const url = '/submissions/' + encodeURIComponent(log.id);
            return '<tr><td><a class="mono dim" href="' + url + '">#' + escapeHtml(log.id) + '</a></td>' +
                '<td>' + profile + '</td><td><a href="' + url + '">' +
                escapeHtml(log.problem_id) + ' · ' + escapeHtml(log.problem_title) + '</a></td>' +
                '<td>' + escapeHtml(log.language) + '</td><td><span class="pill ' +
                escapeHtml(log.result_code) + '">' + escapeHtml(log.result) + '</span></td>' +
                '<td><span class="mono">' + escapeHtml(log.time) + '</span></td></tr>';
        }).join('');
        window.MathJax?.typesetPromise?.([logBox]).catch(() => {});
    }

    async function refreshHomeStatus() {
        try {
            const response = await fetch('/api/home-status', { cache: 'no-store' });
            if (!response.ok) return;
            const data = await response.json();
            if (judgeable) judgeable.textContent = formatNumber(data.judgeable_problem_count);
            if (today) today.textContent = formatNumber(data.today_submission_count);
            if (online) online.textContent = formatNumber(data.online_user_count);
            renderLogs(data.recent_submissions || []);
        } catch (error) {
            // 최초 렌더링 값 유지
        }
    }

    refreshHomeStatus();
    window.setInterval(refreshHomeStatus, 8000);
})();
