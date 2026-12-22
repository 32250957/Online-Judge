// Language and receiver aware CodeMirror 5 completions. No network or persistent index.
(() => {
    const common = 'if else for while do switch case default break continue return void char int long float double short static const sizeof';
    const words = {
        python: 'False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield match case abs all any bool chr dict divmod enumerate filter float format input int len list map max min next open ord pow print range reversed round set sorted str sum tuple zip isinstance type',
        c: common + ' auto enum extern goto inline register restrict signed struct typedef union unsigned volatile size_t NULL stdin stdout stderr printf scanf fprintf fgets puts getchar putchar malloc calloc free realloc atoi qsort memset memcpy strlen strcmp strcpy strcat sprintf sqrt pow abs',
        cpp: common + ' auto bool catch class constexpr delete enum explicit false friend inline namespace new nullptr operator override private protected public signed struct template this throw true try typedef typename unsigned using virtual std string vector pair map set unordered_set unordered_map priority_queue queue stack deque array cin cout endl sort max min lower_bound upper_bound reverse swap make_pair push_back emplace_back',
        java: 'abstract boolean break byte case catch char class continue default do double else enum extends false final finally float for if implements import instanceof int interface long new null package private protected public return short static super switch this throw throws true try void while String StringBuilder System Scanner BufferedReader InputStreamReader IOException Integer Long Double Math Arrays Collections ArrayList HashMap HashSet PriorityQueue Queue ArrayDeque List Map Set'
    };
    const receivers = {
        python: {sys:'stdin stdout setrecursionlimit exit', stdin:'read readline readlines', stdout:'write flush', math:'ceil floor sqrt log gcd lcm factorial pi inf', heapq:'heappush heappop heapify', '*':'append extend insert pop sort reverse remove index count split strip join replace lower upper items keys values get add discard'},
        cpp: {std:words.cpp.split(' std ')[1] + ' ios getline fixed setprecision accumulate', ios:'sync_with_stdio', cin:'tie get getline ignore', '*':'push_back pop_back emplace_back push pop top front back begin end size length empty clear insert erase find substr reserve resize'},
        c: {},
        java: {System:'out in err arraycopy currentTimeMillis', out:'print println printf flush', err:'print println printf', Math:'min max pow sqrt abs ceil floor round', Integer:'parseInt valueOf MAX_VALUE MIN_VALUE', Long:'parseLong valueOf MAX_VALUE MIN_VALUE', Arrays:'sort fill binarySearch asList', Collections:'sort reverse min max', '*':'nextInt nextLong nextLine next readLine append charAt substring length add remove size get set put containsKey equals toString split'}
    };
    function choices(lang, line, source, manual) {
        const match = /([a-zA-Z_]\w*)(\.|::|->)([a-zA-Z_]\w*)?$/.exec(line);
        const prefix = match ? match[3] || '' : line.match(/[a-zA-Z_]\w*$/)?.[0] || '';
        const receiver = match?.[1];
        if (!manual && !receiver && prefix.length < 2) return [];
        const pool = receivers[lang];
        if (!pool) return [];
        let candidates;
        if (receiver) {
            const members = Object.hasOwn(pool, receiver) ? pool[receiver] : pool['*'] || '';
            candidates = members.split(' ');
        } else if (/^\s*#\s*\w*$/.test(line) && ['c','cpp'].includes(lang)) {
            candidates = ['include','define','ifdef','ifndef','endif','pragma'];
        } else {
            const identifiers = source.match(/[a-zA-Z_]\w*/g) || [];
            candidates = [...words[lang].split(' '), ...identifiers.reverse()];
        }
        return [...new Set(candidates)].filter(w => w && w.length <= 128 && w !== prefix && w.startsWith(prefix)).slice(0,32);
    }
    function attach(cm, lang, enabled) {
        function hint(editor, manual) {
            const pos = editor.getCursor(), token = editor.getTokenAt(pos);
            if (!enabled.checked || editor.somethingSelected() || /comment|string/.test(token.type)) return;
            const line = editor.getLine(pos.line), before = line.slice(Math.max(0, pos.ch-192), pos.ch);
            if (/^\w{192}$/.test(before)) return;
            const prefix = before.match(/[a-zA-Z_]\w*$/)?.[0] || '';
            const rest = line.slice(pos.ch).match(/^\w*/)[0].length;
            const nearby = editor.getRange({line:Math.max(0,pos.line-150),ch:0},pos);
            const list = choices(lang(), before, nearby, manual);
            if (!list.length) return;
            return {list,from:{line:pos.line,ch:pos.ch-prefix.length},to:{line:pos.line,ch:pos.ch+rest}};
        }
        function open(manual) {
            if (!cm.hasFocus() || cm.state.completionActive || !hint(cm,manual)) return;
            cm.showHint({hint:editor => hint(editor,manual), completeSingle:false, alignWithWord:true});
        }
        cm.addKeyMap({'Ctrl-Space':()=>open(true),'Cmd-Space':()=>open(true)});
        cm.on('inputRead',(_,change)=>{
            if (change.origin === '+input' && /^[\w.:>]$/.test(change.text[0])) open(false);
        });
        cm.on('swapDoc',()=>cm.closeHint());
        enabled.addEventListener('change',()=>cm.closeHint());
    }
    if (typeof module !== 'undefined') module.exports = {choices};
    else window.GOJCompletion = {attach};
})();
