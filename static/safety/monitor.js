/* ==========================================================================
   实时监测工作台 — 表现层

   三件事：
   1) 把摄像头画面交给后台判定（4 fps 抓帧上传）
   2) 把后台返回的区域和骨架画到画面上（红框 / 绿框 / 黄框 + 骨架）
   3) 把结果翻译成老板看得懂的三件事：现在什么状态、刚才喊了什么、喊了几次
   ========================================================================== */
(function () {
    "use strict";

    var $ = function (id) { return document.getElementById(id); };

    var preview = $("cameraPreview");
    var canvas = $("zoneCanvas");
    var ctx = canvas ? canvas.getContext("2d") : null;
    var openBtn = $("openCameraBtn");
    var stopBtn = $("stopCameraBtn");
    var standby = $("stageStandby");
    var panel = $("cameraPanel");
    var band = $("resultBand");
    var stateWord = $("stateWord");
    var stateIcon = $("stateIcon");
    var stateSub = $("stateSub");
    var alertSentence = $("alertSentence");
    var alertMeta = $("alertMeta");
    var countValue = $("alertCount");
    var countSub = $("countSub");
    var feedList = $("alertFeed");
    var speakerCard = $("speakerCard");
    var speakerWord = $("speakerWord");
    var speakerNote = $("speakerNote");
    var announce = $("announce");
    var announceText = $("announceText");
    var audioMeter = $("audioMeter");
    var legendList = $("legendList");
    var legendToggle = $("legendToggle");
    var linkPill = $("linkState");
    var ruleSwitchesEl = $("ruleSwitches");
    var ruleSwitchCount = $("ruleSwitchCount");
    var rulesAllOnBtn = $("rulesAllOnBtn");
    var rulesAllOffBtn = $("rulesAllOffBtn");
    var rulesFoldBtn = $("rulesFoldBtn");
    var ruleItems = [];

    var CAPTURE_INTERVAL_MS = 250;   // 4 fps 上传帧，平衡延迟与负载
    var MAX_CAPTURE_WIDTH = 960;     // 缩到 960 宽，推理够用
    var SPEAKER_POLL_MS = 1200;
    var EVENTS_POLL_MS = 4000;

    var stream = null;
    var captureTimer = null;
    var captureInFlight = false;
    var zones = null;
    var frameSize = { width: 1280, height: 720 };
    var latestPoses = [];
    var lastEventId = null;
    var todayCount = 0;
    var pendingCount = 0;
    var seenIds = {};
    var alertSequence = 0;
    var lastAlert = null;
    var speakerState = { state: "idle", current_message: "", last_message: "" };
    var announceHoldUntil = 0;
    var kiosk = false;

    var SKELETON = [
        ["left_shoulder", "right_shoulder"], ["left_shoulder", "left_elbow"], ["left_elbow", "left_wrist"],
        ["right_shoulder", "right_elbow"], ["right_elbow", "right_wrist"],
        ["left_shoulder", "left_hip"], ["right_shoulder", "right_hip"], ["left_hip", "right_hip"],
        ["left_hip", "left_knee"], ["left_knee", "left_ankle"], ["right_hip", "right_knee"], ["right_knee", "right_ankle"]
    ];

    var ZONE_STYLE = {
        danger: { stroke: "#ff3b30", fill: "rgba(255,59,48,0.10)", dash: [], label: "危险区" },
        work: { stroke: "#34c759", fill: "rgba(52,199,89,0.10)", dash: [], label: "作业区" },
        two_hand: { stroke: "#ffd60a", fill: "rgba(255,214,10,0.10)", dash: [6, 4], label: "双手操作位" }
    };

    var STATE_ICON = {
        safe: '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><path d="m8.5 12.2 2.4 2.4 4.6-4.8"/></svg>',
        warning: '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 3.2 21.4 20H2.6z"/><path d="M12 9.6v4.2"/><circle cx="12" cy="17" r=".9" fill="currentColor" stroke="none"/></svg>',
        critical: '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M8.2 2.6h7.6L21.4 8.2v7.6L15.8 21.4H8.2L2.6 15.8V8.2z"/><path d="M12 7.6v5"/><circle cx="12" cy="16.2" r=".9" fill="currentColor" stroke="none"/></svg>',
        idle: '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/></svg>'
    };

    var SEV_ICON = {
        critical: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M8.2 2.6h7.6L21.4 8.2v7.6L15.8 21.4H8.2L2.6 15.8V8.2z"/><path d="M12 6.5h1.4v7H12zM12 15.2h1.4v1.6H12z" fill="#fff"/></svg>',
        high: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2.6 22 20.6H2z"/><path d="M11.2 8.6h1.6v6h-1.6zM11.2 16h1.6v1.6h-1.6z" fill="#fff"/></svg>',
        medium: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="12" r="10"/><path d="M11.2 6.6h1.6v7h-1.6zM11.2 15.4h1.6v1.6h-1.6z" fill="#fff"/></svg>',
        low: '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="12" r="5"/></svg>'
    };

    var SPEAKER_ICON = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3.2L12 5.4v13.2L7.2 14.5H4z"/><path class="wave" d="M15.6 9.4a4 4 0 0 1 0 5.2"/><path class="wave" d="M18.2 7a7.6 7.6 0 0 1 0 10"/><path class="wave" d="M20.7 4.6a11 11 0 0 1 0 14.8"/></svg>';

    var VOICE_ON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3.2L12 5.4v13.2L7.2 14.5H4z"/><path d="m16 9.5 2.4 2.4 4-4.6"/></svg>';
    var VOICE_OFF = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9.5h3.2L12 5.4v13.2L7.2 14.5H4z"/><path d="m16 9.5 5 5M21 9.5l-5 5"/></svg>';

    /* ---------------------------------------------------------------- 工具 */

    function esc(value) {
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }

    function clockOf(iso) {
        var date = new Date(iso);
        if (isNaN(date.getTime())) return "";
        return date.toLocaleTimeString("zh-CN", { hour12: false });
    }

    function isToday(iso) {
        var date = new Date(iso);
        if (isNaN(date.getTime())) return false;
        var today = new Date();
        return date.getFullYear() === today.getFullYear()
            && date.getMonth() === today.getMonth()
            && date.getDate() === today.getDate();
    }

    function severityLabel(severity) {
        if (severity === "critical") return "严重";
        if (severity === "high") return "高";
        if (severity === "medium") return "中";
        return "低";
    }

    /* ------------------------------------------------------- 画面叠加层绘制 */

    function resizeCanvas() {
        if (!canvas || !panel) return;
        var rect = panel.getBoundingClientRect();
        var dpr = Math.min(window.devicePixelRatio || 1, 2);
        canvas.width = Math.max(1, Math.round(rect.width * dpr));
        canvas.height = Math.max(1, Math.round(rect.height * dpr));
        if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        drawOverlay();
    }

    function project(x, y, box) {
        var scale = Math.max(box.w / frameSize.width, box.h / frameSize.height);
        var ox = (box.w - frameSize.width * scale) / 2;
        var oy = (box.h - frameSize.height * scale) / 2;
        return [ox + x * scale, oy + y * scale];
    }

    function drawOverlay() {
        if (!ctx || !canvas) return;
        var rect = canvas.getBoundingClientRect();
        var box = { w: rect.width, h: rect.height };
        ctx.clearRect(0, 0, box.w, box.h);
        if (!zones) return;

        drawZone(zones.danger, "danger", box);
        drawZone(zones.work, "work", box);
        (zones.two_hand || []).forEach(function (zone) { drawZone(zone, "two_hand", box); });

        latestPoses.forEach(function (pose) { drawPose(pose, box); });
    }

    function drawZone(zone, key, box) {
        if (!zone || !zone.polygon || zone.polygon.length < 3) return;
        var style = ZONE_STYLE[key];
        var points = zone.polygon.map(function (point) {
            return project(point[0] * frameSize.width, point[1] * frameSize.height, box);
        });
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(points[0][0], points[0][1]);
        for (var i = 1; i < points.length; i++) ctx.lineTo(points[i][0], points[i][1]);
        ctx.closePath();
        ctx.fillStyle = style.fill;
        ctx.fill();
        ctx.setLineDash(style.dash);
        ctx.strokeStyle = style.stroke;
        ctx.lineWidth = key === "danger" && lastAlert && lastAlert.severity === "critical" ? 3 : 2;
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.restore();

        drawZoneLabel(points, zone.label || style.label, style.stroke, box);
    }

    function drawZoneLabel(points, label, color, box) {
        if (!label) return;
        var top = points.reduce(function (acc, point) {
            return point[1] < acc[1] ? point : acc;
        }, points[0]);
        ctx.save();
        ctx.font = '600 12px "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
        var width = ctx.measureText(label).width + 12;
        var height = 20;
        var x = Math.max(2, Math.min(top[0], box.w - width - 2));
        var y = top[1] + height + 2 > box.h ? top[1] - height - 2 : top[1] + 2;
        ctx.fillStyle = color;
        if (ctx.roundRect) {
            ctx.beginPath();
            ctx.roundRect(x, y, width, height, 4);
            ctx.fill();
        } else {
            ctx.fillRect(x, y, width, height);
        }
        ctx.fillStyle = "#0a0e14";
        ctx.fillText(label, x + 6, y + 14);
        ctx.restore();
    }

    function drawPose(pose, box) {
        var points = pose.keypoints || {};
        ctx.save();
        ctx.strokeStyle = "rgba(255,255,255,0.9)";
        ctx.lineWidth = 2;
        SKELETON.forEach(function (pair) {
            var a = points[pair[0]];
            var b = points[pair[1]];
            if (!a || !b || a.c < 0.35 || b.c < 0.35) return;
            var pa = project(a.x, a.y, box);
            var pb = project(b.x, b.y, box);
            ctx.beginPath();
            ctx.moveTo(pa[0], pa[1]);
            ctx.lineTo(pb[0], pb[1]);
            ctx.stroke();
        });
        Object.keys(points).forEach(function (name) {
            var point = points[name];
            if (point.c < 0.35) return;
            var p = project(point.x, point.y, box);
            var isHand = name === "left_wrist" || name === "right_wrist";
            ctx.beginPath();
            ctx.arc(p[0], p[1], isHand ? 5 : 3, 0, Math.PI * 2);
            ctx.fillStyle = isHand ? "#ffd60a" : "#34c759";
            ctx.fill();
            if (isHand) {
                ctx.strokeStyle = "rgba(10,14,20,0.65)";
                ctx.lineWidth = 1.5;
                ctx.stroke();
            }
        });
        ctx.restore();
    }

    /* ------------------------------------------------------------ 配置加载 */

    function loadConfig() {
        return fetch("/safety/api/config").then(function (response) { return response.json(); })
            .then(function (data) {
                zones = data.zones || null;
                if (zones && zones.frame) {
                    frameSize = { width: zones.frame.width, height: zones.frame.height };
                }
                renderLegend();
                resizeCanvas();
            })
            .catch(function () { /* 没有配置也要能开摄像头 */ });
    }

    function renderLegend() {
        if (!legendList) return;
        var items = [];
        if (zones && zones.danger) items.push(["danger", zones.danger.label || "危险区"]);
        if (zones && zones.work) items.push(["work", zones.work.label || "作业区"]);
        var hands = (zones && zones.two_hand) || [];
        if (hands.length) items.push(["two_hand", hands[0].label || "双手操作位"]);
        if (!items.length) {
            legendList.innerHTML = '<li class="vp-legend-empty">未配置区域</li>';
            return;
        }
        legendList.innerHTML = items.map(function (item) {
            var style = ZONE_STYLE[item[0]];
            return '<li><i style="background:' + style.stroke + '"></i>' + esc(item[1]) + "</li>";
        }).join("");
    }

    /* ---------------------------------------------------------- 摄像头链路 */

    function startCamera() {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            showEngineError("当前浏览器不支持调用摄像头，请改用现场 USB / RTSP 摄像头");
            return;
        }
        navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720 }, audio: false })
            .then(function (mediaStream) {
                stream = mediaStream;
                preview.srcObject = stream;
                return new Promise(function (resolve) {
                    if (preview.readyState >= 2) return resolve();
                    preview.onloadedmetadata = function () { resolve(); };
                });
            })
            .then(function () {
                standby.hidden = true;
                panel.dataset.state = "safe";
                setLink("摄像头已开启", "good");
                openBtn.hidden = true;
                stopBtn.hidden = false;
                setBandState("safe", "安全作业中", "摄像头在线 · 监测中");
                captureTimer = setInterval(captureAndUploadFrame, CAPTURE_INTERVAL_MS);
            })
            .catch(function (err) {
                showEngineError("摄像头权限被拒，请在浏览器地址栏允许摄像头，或改用现场 USB / RTSP 摄像头");
                setLink("摄像头未开启", "warn");
            });
    }

    function stopCamera() {
        if (captureTimer) { clearInterval(captureTimer); captureTimer = null; }
        if (stream) { stream.getTracks().forEach(function (track) { track.stop(); }); stream = null; }
        preview.srcObject = null;
        standby.hidden = false;
        standby.classList.remove("is-error");
        setLink("摄像头未开启", "");
        openBtn.hidden = false;
        stopBtn.hidden = true;
        setBandState("idle", "监测已暂停", "开启摄像头后开始监测");
        latestPoses = [];
        drawOverlay();
    }

    function showEngineError(message) {
        standby.hidden = false;
        standby.classList.add("is-error");
        standby.querySelector("b").textContent = "识别引擎未就绪";
        standby.querySelector("span").textContent = message;
        setLink("引擎未就绪", "warn");
        setBandState("critical", "识别引擎未就绪", message);
    }

    function setLink(text, mode) {
        if (!linkPill) return;
        linkPill.innerHTML = '<i class="live-dot" style="animation:none;background:' +
            (mode === "good" ? "var(--safe-300)" : mode === "warn" ? "var(--warn-300)" : "var(--n-400)") +
            '"></i>' + esc(text);
        linkPill.className = "pill" + (mode ? " " + mode : "");
    }

    async function captureAndUploadFrame() {
        if (captureInFlight || !stream || !preview.videoWidth) return;
        captureInFlight = true;
        try {
            var width = preview.videoWidth;
            var height = preview.videoHeight;
            var scale = Math.min(1, MAX_CAPTURE_WIDTH / width);
            var targetWidth = Math.max(1, Math.round(width * scale));
            var targetHeight = Math.max(1, Math.round(height * scale));
            var shot = document.createElement("canvas");
            shot.width = targetWidth;
            shot.height = targetHeight;
            shot.getContext("2d").drawImage(preview, 0, 0, targetWidth, targetHeight);
            var blob = await new Promise(function (resolve) { shot.toBlob(resolve, "image/jpeg", 0.7); });
            if (!blob) return;
            var form = new FormData();
            form.append("frame", blob, "frame.jpg");
            var response = await fetch("/safety/api/frame", { method: "POST", body: form });
            var data = await response.json().catch(function () { return { status: "error", detail: "响应解析失败" }; });
            if (data.status !== "ok") {
                standby.classList.remove("is-error");
                standby.hidden = false;
                standby.querySelector("b").textContent = "识别引擎未就绪";
                standby.querySelector("span").textContent = data.detail || "推理服务没有响应";
                setLink("引擎未就绪", "warn");
                return;
            }
            if (data.frame_size) frameSize = data.frame_size;
            latestPoses = data.poses || [];
            drawOverlay();
            handleAlerts(data.alerts || []);
        } catch (err) {
            setLink("上传中断", "warn");
        } finally {
            captureInFlight = false;
        }
    }

    /* ------------------------------------------------------------ 告警处理 */

    function handleAlerts(alerts) {
        if (!alerts.length) return;
        alerts.forEach(function (alert) {
            if (!alert.id || seenIds[alert.id]) return;
            seenIds[alert.id] = true;
            onNewAlert(alert);
        });
    }

    function onNewAlert(alert) {
        lastEventId = alert.id;
        lastAlert = alert;
        alertSequence += 1;
        var severity = alert.severity === "critical" ? "critical" : "warning";
        var word = severity === "critical" ? "检测到危险" : "需要提醒";
        setBandState(severity, word, "摄像头在线 · 监测中");
        alertSentence.textContent = alert.message || "检测到危险动作，请立即检查";
        alertSentence.classList.remove("is-muted");
        panel.dataset.state = severity;
        showAnnounce(alert);
        refreshEvents();
    }

    function setBandState(state, word, sub) {
        band.dataset.state = state;
        stateWord.textContent = word;
        if (stateIcon) stateIcon.innerHTML = STATE_ICON[state] || STATE_ICON.idle;
        if (sub) stateSub.textContent = sub;
    }

    function showAnnounce(alert) {
        if (!announce) return;
        announce.hidden = false;
        announce.classList.remove("is-leaving");
        announce.dataset.severity = alert.severity === "critical" ? "critical" : "warning";
        announceText.textContent = alert.message || "";
        if (audioMeter) audioMeter.hidden = false;
        announceHoldUntil = Date.now() + 3200;
    }

    function hideAnnounce() {
        if (!announce || announce.hidden) return;
        announce.classList.add("is-leaving");
        var timer = setTimeout(function () {
            announce.hidden = true;
            announce.classList.remove("is-leaving");
        }, 180);
        if (audioMeter) audioMeter.hidden = true;
        return timer;
    }

    /* ------------------------------------------------------ 告警记录与计数 */

    async function refreshEvents() {
        try {
            var response = await fetch("/safety/api/events?limit=60");
            var events = await response.json();
            if (!Array.isArray(events)) return;
            var today = 0;
            var pending = 0;
            events.forEach(function (event) {
                if (isToday(event.created_at)) {
                    today += 1;
                    if (!event.acknowledged) pending += 1;
                }
            });
            todayCount = today;
            pendingCount = pending;
            renderCount();
            renderFeed(events);
        } catch (err) {
            /* 事件接口失败不影响监测 */
        }
    }

    function renderCount() {
        var previous = countValue.textContent;
        countValue.textContent = String(todayCount);
        countValue.parentNode.classList.toggle("is-zero", todayCount === 0);
        if (previous !== String(todayCount) && todayCount > 0) {
            countValue.parentNode.classList.remove("bump");
            void countValue.parentNode.offsetWidth;
            countValue.parentNode.classList.add("bump");
        }
        countSub.innerHTML = todayCount === 0
            ? "今日累计 · 全部已处理"
            : "今日累计 · " + (pendingCount > 0
                ? '<span class="pending">待确认 ' + pendingCount + "</span>"
                : "全部已处理");
    }

    function renderFeed(events) {
        if (!feedList) return;
        if (!events.length) {
            feedList.innerHTML = '<li class="feed-empty">' +
                '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M12 3 4.5 6v5.4c0 4.3 3 8.3 7.5 9.6 4.5-1.3 7.5-5.3 7.5-9.6V6z"/><path d="m9 12 2.2 2.2L15.4 10"/></svg>' +
                "<b>还没有告警记录</b>" +
                "<span>工位运行正常。开启摄像头后，识别到危险动作会自动记录在这里。</span></li>";
            return;
        }
        feedList.innerHTML = events.slice(0, 8).map(function (event) {
            var severity = event.severity === "critical" ? "critical" : "high";
            var spoken = !!event.voice_spoken_at;
            var acked = !!event.acknowledged;
            return '<li class="feed-item' + (acked ? " is-acked" : "") + '" data-severity="' + severity + '">' +
                '<div class="feed-row">' +
                '<span class="sev-badge" data-severity="' + severity + '">' + (SEV_ICON[severity] || "") +
                severityLabel(event.severity) + "</span>" +
                '<span class="feed-name">' + esc(event.rule_name) + "</span>" +
                '<span class="feed-time">' + esc(clockOf(event.created_at)) + "</span>" +
                "</div>" +
                '<div class="feed-text">' + esc(event.message) + "</div>" +
                '<div class="feed-tags">' +
                '<span class="voice-tag' + (spoken ? " is-spoken" : "") + '">' +
                (spoken ? VOICE_ON : VOICE_OFF) + (spoken ? "已播报" : "未播报") + "</span>" +
                '<span class="state-chip' + (acked ? " is-acked" : "") + '">' + (acked ? "已确认" : "待确认") + "</span>" +
                "</div></li>";
        }).join("");
    }

    /* ------------------------------------------------------------ 监测项目开关 */

    async function loadRules() {
        if (!ruleSwitchesEl) return;
        try {
            var response = await fetch("/safety/api/rules");
            if (!response.ok) return;
            var data = await response.json();
            ruleItems = data.rules || [];
            renderRuleSwitches();
        } catch (err) {
            /* 不影响主监测流程 */
        }
    }

    function renderRuleSwitches() {
        if (!ruleSwitchesEl) return;
        var enabledCount = ruleItems.filter(function (item) { return !!item.enabled; }).length;
        if (ruleSwitchCount) {
            ruleSwitchCount.textContent = enabledCount + "/" + ruleItems.length;
        }
        ruleSwitchesEl.innerHTML = ruleItems.map(function (item) {
            var on = !!item.enabled;
            var sev = item.severity === "critical" ? "critical" : "high";
            return '<button type="button" class="rule-chip' + (on ? " is-on" : "") + '" ' +
                'data-rule-id="' + esc(item.id) + '" data-severity="' + sev + '" ' +
                'aria-pressed="' + (on ? "true" : "false") + '" ' +
                'title="' + (on ? "点击暂停此项监测" : "点击开启此项监测") + '">' +
                '<span class="rule-chip-dot" aria-hidden="true"></span>' +
                '<span class="rule-chip-name">' + esc(item.name) + "</span>" +
                "</button>";
        }).join("");

        var chips = ruleSwitchesEl.querySelectorAll(".rule-chip");
        chips.forEach(function (btn) {
            btn.addEventListener("click", function () {
                var id = btn.getAttribute("data-rule-id");
                var current = ruleItems.find(function (r) { return r.id === id; });
                if (!current) return;
                toggleSingleRule(id, !current.enabled);
            });
        });
    }

    async function toggleSingleRule(ruleId, nextEnabled) {
        ruleItems = ruleItems.map(function (r) {
            return r.id === ruleId ? Object.assign({}, r, { enabled: nextEnabled }) : r;
        });
        renderRuleSwitches();
        try {
            var response = await fetch("/safety/api/rules/" + encodeURIComponent(ruleId), {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ enabled: !!nextEnabled })
            });
            if (response.ok) {
                var data = await response.json();
                if (data.rules) {
                    ruleItems = data.rules;
                    renderRuleSwitches();
                }
            }
        } catch (err) {
            loadRules();
        }
    }

    async function toggleAllRules(enabled) {
        ruleItems = ruleItems.map(function (r) {
            return Object.assign({}, r, { enabled: !!enabled });
        });
        renderRuleSwitches();
        try {
            var response = await fetch("/safety/api/rules", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ enabled: !!enabled })
            });
            if (response.ok) {
                var data = await response.json();
                if (data.rules) {
                    ruleItems = data.rules;
                    renderRuleSwitches();
                }
            }
        } catch (err) {
            loadRules();
        }
    }

    /* ------------------------------------------------------------ 播报状态 */

    async function pollSpeaker() {
        try {
            var response = await fetch("/safety/api/speaker");
            var data = await response.json();
            speakerState = data;
            renderSpeaker(data);
        } catch (err) {
            /* 播报接口失败不影响监测 */
        }
    }

    function renderSpeaker(data) {
        if (!speakerCard) return;
        var state = data.state || "idle";
        speakerCard.dataset.state = state;
        var icon = speakerCard.querySelector(".speaker-icon");
        if (icon) icon.innerHTML = SPEAKER_ICON;
        if (state === "speaking") {
            speakerWord.textContent = "正在播报";
            speakerNote.textContent = data.current_message || "";
        } else if (state === "error") {
            speakerWord.textContent = "播报失败";
            speakerNote.textContent = data.error || "这条告警没有通过喇叭播报，请人工提醒";
        } else if (state === "disabled") {
            speakerWord.textContent = "播报已关闭";
            speakerNote.textContent = "当前配置未开启语音，请联系部署方";
        } else if (data.last_message) {
            speakerWord.textContent = "已播报";
            speakerNote.textContent = "上次播报 " + clockOf(data.last_spoken_at) + " · " + data.last_message;
        } else {
            speakerWord.textContent = "喇叭就绪";
            speakerNote.textContent = "等待告警，将自动播报";
        }

        if (state === "speaking") {
            announceHoldUntil = Date.now() + 2500;
            if (announce && announce.hidden) {
                announce.hidden = false;
                announce.classList.remove("is-leaving");
                announce.dataset.severity = lastAlert && lastAlert.severity === "critical" ? "critical" : "warning";
                announceText.textContent = data.current_message || "";
                if (audioMeter) audioMeter.hidden = false;
            }
        } else if (Date.now() > announceHoldUntil) {
            hideAnnounce();
        }

        // 播报状态写回结果带副行：老板能直接看到「喇叭已播报 / 未播报」。
        if (lastAlert && alertMeta) {
            var spoken = !!lastAlert.voice_spoken_at ||
                (data.last_event_id && data.last_event_id === lastAlert.id);
            alertMeta.innerHTML = esc(lastAlert.rule_name || "") + " · " + esc(clockOf(lastAlert.created_at)) +
                " · " + (spoken
                    ? '<span class="voice-ok">喇叭已播报</span>'
                    : '<span class="voice-miss">未播报</span>');
        }
    }

    /* ---------------------------------------------------------------- 启动 */

    // 给自动化检查和演示脚本留的小钩子：可以注入一条告警、看区域框画得对不对。
    window.IPGMonitor = {
        onNewAlert: onNewAlert,
        setZones: function (value) {
            zones = value;
            if (value && value.frame) frameSize = value.frame;
            renderLegend();
            drawOverlay();
        },
        setPoses: function (value) {
            latestPoses = value || [];
            drawOverlay();
        },
        drawOverlay: drawOverlay
    };

    function setUp() {
        openBtn.addEventListener("click", startCamera);
        stopBtn.addEventListener("click", stopCamera);
        if (legendToggle && legendList) {
            legendToggle.addEventListener("click", function () {
                legendList.hidden = !legendList.hidden;
            });
        }
        window.addEventListener("resize", resizeCanvas);
        if (window.ResizeObserver && panel) {
            new ResizeObserver(resizeCanvas).observe(panel);
        }
        loadConfig();
        loadRules();
        refreshEvents();
        pollSpeaker();
        if (rulesAllOnBtn) {
            rulesAllOnBtn.addEventListener("click", function () { toggleAllRules(true); });
        }
        if (rulesAllOffBtn) {
            rulesAllOffBtn.addEventListener("click", function () { toggleAllRules(false); });
        }
        if (rulesFoldBtn && ruleSwitchesEl) {
            rulesFoldBtn.addEventListener("click", function () {
                var nextHidden = !ruleSwitchesEl.hidden;
                ruleSwitchesEl.hidden = nextHidden;
                rulesFoldBtn.textContent = nextHidden ? "展开" : "收起";
                rulesFoldBtn.setAttribute("aria-expanded", nextHidden ? "false" : "true");
            });
        }
        setInterval(refreshEvents, EVENTS_POLL_MS);
        setInterval(pollSpeaker, SPEAKER_POLL_MS);
        setInterval(function () {
            if (announce && !announce.hidden && Date.now() > announceHoldUntil) hideAnnounce();
        }, 500);

        // 车间大屏 / 笔记本切换
        var toggle = document.createElement("button");
        toggle.className = "kiosk-toggle";
        toggle.type = "button";
        var stored = null;
        try { stored = window.localStorage.getItem("ipg-kiosk"); } catch (err) { stored = null; }
        kiosk = stored === "1";
        var applyKiosk = function () {
            document.body.classList.toggle("kiosk", kiosk);
            toggle.textContent = kiosk ? "切换到笔记本视图" : "切换到车间大屏";
            try { window.localStorage.setItem("ipg-kiosk", kiosk ? "1" : "0"); } catch (err) { /* 隐私模式 */ }
        };
        toggle.addEventListener("click", function () { kiosk = !kiosk; applyKiosk(); });
        applyKiosk();
        var footer = document.querySelector(".foot-inner");
        if (footer) footer.appendChild(toggle);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", setUp);
    } else {
        setUp();
    }
})();
