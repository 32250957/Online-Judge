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
    // Only narrow suggestions for simple, recognizable declarations in nearby lines.
    const typed = {
        python: {
            list:'append extend insert pop sort reverse remove index count clear copy',
            dict:'items keys values get pop update clear setdefault copy',
            set:'add discard remove pop update union intersection clear',
            str:'split strip join replace lower upper startswith endswith find count'
        },
        java: {
            Scanner:'nextInt nextLong nextLine next nextDouble hasNext hasNextInt close',
            String:'charAt substring length contains equals indexOf split trim toCharArray',
            StringBuilder:'append delete insert length reverse setCharAt toString',
            ArrayList:'add get set remove size clear contains isEmpty',
            HashMap:'put get getOrDefault containsKey remove size keySet values entrySet'
        },
        cpp: {
            vector:'push_back pop_back emplace_back front back begin end size empty clear insert erase reserve resize at',
            string:'push_back pop_back begin end size length empty clear insert erase find substr append at',
            queue:'push pop front back size empty emplace',
            stack:'push pop top size empty emplace',
            priority_queue:'push pop top size empty emplace'
        }
    };
    function infer(lang,name,source) {
        if (!typed[lang]) return '';
        for (const line of source.slice(-12000).split('\n').reverse()) {
            if (line.length>320) continue;
            if (lang==='python') {
                const m=line.match(/^\s*(\w+)\s*=\s*(?!=)(.*)$/);
                if (!m || m[1]!==name) continue;
                const value=m[2];
                if (/^(list\(|\[)/.test(value)) return 'list';
                if (/^(dict\(|\{\s*\}|\{[^}]*:)/.test(value)) return 'dict';
                if (/^(set\(|\{)/.test(value)) return 'set';
                if (/^(str\(|['"])/.test(value)) return 'str';
                return '';
            }
            const m=line.match(/^\s*(?:(?:const|final)\s+)?(?:std::|java\.util\.)?(\w+)(?:<[^;]+>)?\s+(\w+)\b/);
            if (m && m[2]===name && Object.hasOwn(typed[lang],m[1])) return m[1];
        }
        return '';
    }
    function choices(lang, line, source, manual) {
        const match = /([a-zA-Z_]\w*)(\.|::|->)([a-zA-Z_]\w*)?$/.exec(line);
        const prefix = match ? match[3] || '' : line.match(/[a-zA-Z_]\w*$/)?.[0] || '';
        const receiver = match?.[1];
        if (!manual && !receiver && prefix.length < 2) return [];
        const pool = receivers[lang];
        if (!pool) return [];
        let candidates;
        if (receiver) {
            const type=infer(lang,receiver,source);
            const members=type ? typed[lang][type] : Object.hasOwn(pool,receiver) ? pool[receiver] : pool['*'] || '';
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
