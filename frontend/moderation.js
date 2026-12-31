/* 展示层脱敏：不当用语不落到任何界面。
 *
 * 与后端 kb/compliance.py::mask_abuse 是同一套规则，
 * **改一处必须同步改另一处**（后端管读取出口，前端管本地即时渲染）。
 *
 * 覆盖：中文直写 / 谐音变体 / 拼音缩写 / 数字代称。
 * 数字代称（250）只在整条判定为辱骂时才替换——250mm、250 bar 是技术参数。
 */
(function (global) {
    "use strict";

    var TOKEN = "**";

    // 中文脏话 + 谐音变体（大小写、空格、谐音字）
    var CN_RE = new RegExp(
        "傻\\s*[逼比b]|煞\\s*[笔比b]|沙\\s*[逼比b]|蠢\\s*[逼货]|智\\s*障|脑\\s*残|弱\\s*智|" +
        "白\\s*痴|低\\s*能\\s*儿|脑\\s*瘫|王\\s*八\\s*蛋|狗\\s*(?:东\\s*西|杂\\s*种|屎)|" +
        "龟\\s*孙\\s*子|兔\\s*崽\\s*子|婊\\s*子|贱\\s*[人货]|泼\\s*妇|绿\\s*茶\\s*婊|" +
        "去\\s*死|滚\\s*[蛋开]|死\\s*一\\s*边|不\\s*得\\s*好\\s*死|神\\s*经\\s*病|疯\\s*子|" +
        "有\\s*毛\\s*病|脑\\s*子\\s*有\\s*病|废\\s*物|垃\\s*圾", "gi");

    // 拼音缩写：必须带词边界，否则 usb / isbn 会被误伤
    var PINYIN_RES = [
        new RegExp("(?<![a-z])(?:shabi|sha\\s*bi|sha8|nmsl|nms|cnm|caonima|" +
            "caoni\\s*ma|zsb|gbl|wo\\s*cao|wo\\s*ca\\s*ni\\s*ma)(?![a-z])", "gi"),
        new RegExp("(?<![a-z])sb(?![a-z])", "gi")
    ];

    var EN_RES = [
        new RegExp("\\b(?:idiot|moron|stupid\\s+idiot|jerk\\s+off|bastard|dickhead|" +
            "motherfucker|son\\s+of\\s+a\\s+bitch|scumbag)\\b", "gi"),
        new RegExp("\\bfuck(?:ing|ed)?\\s+you\\b", "gi")
    ];

    // 技术参数形态的数字：先保护再还原
    var UNIT_RE = /(?:250|二百五)\s*[a-zA-Zµ°%]{1,4}(?![a-zA-Z0-9])/gi;
    var NUMERIC_RE = /(?:250|二百五|两百五|二五零|２５０)/gi;

    // 指人结构 + 数字辱称：判定"整条是骂人"的依据
    var TARGET_RE = /(你|您|我|他|她|它|咱|咱们|你们|我们|他们|她们|这人|那人|这位|那位|这位客户|这位用户|这位同志|这家伙|这货|大家|各位|某些人)/i;
    var NUMERIC_ABUSE_RE = /(你|您|他|她|你们|他们|这人|那位|这位|这家伙|这货)\s*(?:真|就|也|是|个)*\s*(?:250|二百五)(?![0-9])/i;
    var DIRTY_RE = /(?:你|您|他|她|你们|他们|这人|那货|这货)[^。！？!?\n]{0,6}?(傻逼|傻比|煞笔|沙比|蠢货|智障|脑残|王八蛋|狗东西|婊子|贱人|去死|滚蛋|神经病|白痴|废物|二百五)/i;

    function isAbuse(text) {
        var raw = (text || "").trim();
        if (!raw) return false;
        if (DIRTY_RE.test(raw)) return true;
        if (NUMERIC_ABUSE_RE.test(raw)) return true;
        if (CN_RE.test(raw)) return true;
        for (var i = 0; i < PINYIN_RES.length; i++) {
            PINYIN_RES[i].lastIndex = 0;
            if (PINYIN_RES[i].test(raw)) return true;
        }
        for (var j = 0; j < EN_RES.length; j++) {
            EN_RES[j].lastIndex = 0;
            if (EN_RES[j].test(raw)) return true;
        }
        // 需共现的词：单字脏称 + 指人结构
        var targeted = /白痴|傻|蠢|废物|垃圾|神经病|有病|智障|脑残/;
        if (targeted.test(raw) && TARGET_RE.test(raw)) return true;
        return false;
    }

    /**
     * 脱敏。返回 { text, masked, terms }。
     */
    function maskAbuse(text) {
        var raw = text == null ? "" : String(text);
        if (!raw.trim()) return { text: raw, masked: false, terms: [] };

        var terms = [];
        var protectedList = [];

        // 1) 保护 250mm / 250 bar 这类技术参数
        var work = raw.replace(UNIT_RE, function (m) {
            protectedList.push(m);
            return "\u0000" + (protectedList.length - 1) + "\u0000";
        });

        // 2) 无条件替换
        work = work.replace(CN_RE, function () { terms.push("中文不当用语"); return TOKEN; });
        PINYIN_RES.forEach(function (re) {
            work = work.replace(re, function () { terms.push("拼音缩写"); return TOKEN; });
        });
        EN_RES.forEach(function (re) {
            work = work.replace(re, function () { terms.push("英文不当用语"); return TOKEN; });
        });

        // 3) 数字代称：整条判定为辱骂时才替换
        if (isAbuse(raw)) {
            work = work.replace(NUMERIC_RE, function () { terms.push("数字代称"); return TOKEN; });
        }

        // 4) 还原技术参数
        if (protectedList.length) {
            work = work.replace(/\u0000(\d+)\u0000/g, function (_, n) {
                return protectedList[Number(n)];
            });
        }

        return { text: work, masked: terms.length > 0, terms: terms };
    }

    /** 界面提示文案：说明"有内容被隐去"，但不暴露原文。 */
    var HINTS = {
        "zh-CN": "该内容含不文明用语，已隐去",
        "zh-TW": "該內容含不文明用語，已隱去",
        "en": "This message contained inappropriate language and has been hidden",
        "ja": "この内容には不適切な表現が含まれていたため、非表示にしました",
        "ko": "이 메시지에는 부적절한 표현이 포함되어 가려졌습니다",
        "fr": "Ce message contenait un langage inapproprié et a été masqué",
        "de": "Diese Nachricht enthielt unangemessene Sprache und wurde ausgeblendet",
        "es": "Este mensaje contenía lenguaje inapropiado y se ha ocultado",
        "ru": "В этом сообщении были недопустимые выражения — текст скрыт"
    };

    function maskedHint(lang) {
        return HINTS[lang || "zh-CN"] || HINTS["zh-CN"];
    }

    global.Moderation = {
        maskAbuse: maskAbuse,
        isAbuse: isAbuse,
        maskedHint: maskedHint,
        TOKEN: TOKEN
    };
})(window);
