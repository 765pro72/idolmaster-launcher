// The profile and concert library are kept separate from the desktop preview
// cards. Only the explicit Apply button sends a wardrobe change to the game.
using System;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Linq;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading.Tasks;
using System.Windows.Forms;

sealed partial class ScspWardrobeDialog
{
    public sealed class LiveIndex {
        public Dictionary<string,string> mapping { get; set; }
    }

    readonly Timer stageTimer = new Timer { Interval = 4200 };
    readonly Label connection, targetLabel;
    Base[] originalTargets;
    Base preferred;
    bool changingStage, changingLook, polling, enabledProfile, gameRunning;
    GakuStageClient.Scene stage;
    string sceneKey = "", gameRoot = "";
    Dictionary<string,string> liveIds = new Dictionary<string,string>();
    readonly Dictionary<int, int> concertCounts = new Dictionary<int, int>();
    DateTime liveTime;
    long liveSize;
    sealed class NextLook {
        public string Id, SelectedId, Game;
        public bool Direct;
        public int Part, Slots, GameId;
        public DateTime? Disconnected;
        public DateTime Expires;
    }
    NextLook waitingLook;
    bool canQueue;

    void CancelNext(string message) {
        waitingLook = null;
        stageTimer.Interval = 4200;
        feedback = status.Text = message;
        UpdateActions();
    }

    int PrepareLook(ref string id, int part) {
        if (part > 1) { Profile("publish", id); return 0; }
        int slots;
        var response = Profile(part == 0 ? "prepare-live" : "dress-live", id).Split('|');
        if (response.Length != 2 || !Int32.TryParse(response[0], out slots) || (slots & ~15) != 0 ||
            !Regex.IsMatch(response[1], @"\Arig_[a-f0-9]{1,16}\z"))
            throw new InvalidDataException("配饰检查失败，未应用造型");
        id = response[1];
        return slots;
    }

    async void QueueNext() {
        var look = Selected;
        if (look == null || !look.Ready || !canQueue || changingLook) return;
        var next = new NextLook { SelectedId = look.card.id, Part = parts.SelectedIndex,
            Game = gameRoot, GameId = stage.GameId };
        next.Id = CardFor(look, out next.Direct);
        if (String.IsNullOrEmpty(next.Id)) return;
        changingLook = true;
        UpdateActions();
        feedback = status.Text = "正在准备演出造型…";
        try {
            next.Slots = await Task.Run(() => PrepareLook(ref next.Id, next.Part));
            if (IsDisposed || Disposing) return;
            if (Selected == null || !Selected.Ready || Selected.card.id != next.SelectedId ||
                parts.SelectedIndex != next.Part || !Running(next.GameId)) {
                feedback = status.Text = "选择或游戏状态已变化，请重新选择";
                return;
            }
            next.Expires = DateTime.UtcNow.AddMinutes(10);
            waitingLook = next;
            stageTimer.Interval = 950;
            feedback = status.Text = "仅下一场单人 LIVE 生效   ·   保持衣橱打开，10 分钟内有效";
        } catch (Exception ex) {
            if (!IsDisposed) feedback = status.Text = ex.GetBaseException().Message;
        } finally {
            changingLook = false;
            if (!IsDisposed && !Disposing) { UpdateActions(); PollStage(false); }
        }
    }

    void CheckNext(GakuStageClient.Scene result) {
        var next = waitingLook;
        if (next == null || changingLook) return;
        var now = DateTime.UtcNow;
        if (now >= next.Expires) { CancelNext("等待已超过 10 分钟，请重新选择造型"); return; }
        if (gameRoot != next.Game || !enabledProfile || !gameRunning ||
            (result == null ? !Running(next.GameId) : result.GameId != next.GameId)) {
            CancelNext("游戏已关闭或切换，已取消下场换人");
            return;
        }
        if (Selected == null || !Selected.Ready || Selected.card.id != next.SelectedId ||
            parts.SelectedIndex != next.Part) {
            CancelNext("选择已变化，已取消下场换人");
            return;
        }
        // Loading a concert can block the game thread for a few seconds.
        // Retain only a read-only wait, never replay a write after a timeout.
        if (result == null) {
            if (next.Disconnected == null) next.Disconnected = now;
            if (now - next.Disconnected.Value >= TimeSpan.FromSeconds(40))
                CancelNext("舞台断开超过 40 秒，请重新连接");
            else feedback = status.Text = "正在重新连接舞台，已保留本次选择";
            return;
        }
        if (next.Disconnected != null) {
            next.Disconnected = null;
            feedback = status.Text = "舞台已重新连接，等待单人 LIVE";
        }
        if (result.faulted) { CancelNext("舞台组件异常，已取消下场换人"); return; }
        if (!result.admitted) return;
        if (!result.in_live || result.Candidates.Length > 1 ||
            (result.live_models != null && result.live_models.Length > 1)) {
            CancelNext("当前不是单人 LIVE，请手动选择位置");
            return;
        }
        if (!result.SingleLiveReady) return;
        var person = target.SelectedItem as Base;
        if (person == null || !result.Candidates[0].Matches(person.Actor)) return;
        waitingLook = null;
        stageTimer.Interval = 4200;
        UpdateActions();
        UseLook(false, next);
    }

    static bool Running(int expected = 0) {
        var all = Process.GetProcessesByName("gakumas");
        try { return expected == 0 ? all.Length != 0 : all.Length == 1 && all[0].Id == expected; }
        finally { foreach (var p in all) p.Dispose(); }
    }

    string ReadGameRoot() {
        var file = Path.Combine(desktop, "game-root.txt");
        if (!File.Exists(file)) return "";
        var value = ReadText(file).Trim();
        return Regex.IsMatch(value, @"\A[A-Za-z]:[\\/]") ? Path.GetFullPath(value) : "";
    }

    void ReadLiveIndex() {
        var file = Path.Combine(Path.GetDirectoryName(desktop), "LiveLibrary", "live-cards.json");
        var info = new FileInfo(file);
        DateTime stamp = info.LastWriteTimeUtc;
        long length = info.Exists ? info.Length : 0;
        if (stamp == liveTime && length == liveSize) return;
        var next = info.Exists ? json.Deserialize<LiveIndex>(ReadText(file)) : null;
        var entries = (next == null ? null : next.mapping) ?? new Dictionary<string,string>();
        liveIds = entries.Where(kv => Regex.IsMatch(kv.Value ?? "", @"\Arig_[0-9a-f]{16}\z"))
                         .ToDictionary(kv => kv.Key, kv => kv.Value);
        liveTime = stamp;
        liveSize = length;
        UpdateLiveSummary();
        if (filter.SelectedIndex == 3 || filter.SelectedIndex == 4) FilterRows();
        else {
            // Sync can replace the model while the static row stays selected.
            if (Selected != null && Selected.Ready && !Selected.Person) SelectItem();
            else UpdateSelectionCaption();
            list.Invalidate();
        }
    }

    bool CanPerform(Look look) {
        return look != null && look.Ready && liveIds.ContainsKey(look.card.id);
    }

    void UpdateLiveSummary() {
        int people = rows.Count(x => x.Person && x.Ready);
        int models = rows.Count(x => !x.Person && x.Ready);
        var available = rows.Where(x => !x.Person && CanPerform(x)).ToList();
        int live = available.Count;
        concertCounts.Clear();
        foreach (var byActor in available.Where(x => !x.modelOnly).GroupBy(x => x.character))
            concertCounts[byActor.Key] = byActor.Count();
        total.Text = people + " 位人物     " + models.ToString("N0") + " 套服装     "
                     + live.ToString("N0") + " 套可演出";
    }

    string CardFor(Look item, out bool direct) {
        direct = false;
        if (item == null || !item.Ready) return null;
        string id;
        var match = SourceLook(item);
        // A roster alias can lag behind its outfit after a client update.
        // Only trust the mapping for the exact current native outfit.
        if (match == null) return null;
        if (liveIds.TryGetValue(match.card.id, out id)) {
            direct = true;
            return id;
        }
        // A preview does not prove hair attachments or face motion work.
        // Preserve the independent body-only action for basic fitted clothes.
        return parts.SelectedIndex == 1 ? match.card.id : null;
    }

    Look SourceLook(Look item) {
        if (item == null || !item.Person) return item;
        return rows.FirstOrDefault(r => !r.Person && !r.modelOnly && r.Ready &&
            r.module == item.module && r.character == item.character);
    }

    void ConnectStage() {
        stageTimer.Tick += delegate {
            // Users normally keep the game focused as it enters LIVE. A
            // background refresh applies only an explicitly queued single LIVE.
            if (waitingLook != null || (Visible && WindowState != FormWindowState.Minimized)) PollStage(false);
        };
        Activated += delegate { PollStage(false); };
        stageTimer.Start();
        PollStage(true);
    }

    void SetActors(GakuStageClient.Scene state) {
        stage = state;
        var actors = state == null || state.faulted || !state.admitted ?
            new GakuStageClient.Actor[0] : state.Candidates;
        string key = String.Join("\n", actors.Select(a => a.scene + "/" + a.instance + "/" + a.unique + "/" + a.bodyAsset));
        if (key != sceneKey && !target.DroppedDown) {
            var previous = target.SelectedItem as Base;
            if (previous != null && previous.Actor == null) preferred = previous;
            changingStage = true;
            target.BeginUpdate();
            try {
                target.Items.Clear();
                targetLabel.Text = actors.Length == 0 ? "学园角色" : "舞台位置";
                if (actors.Length == 0) {
                    target.Items.AddRange(originalTargets);
                    target.SelectedItem = preferred;
                } else {
                    int i = 0;
                    foreach (var actor in actors) {
                        string id = Regex.Match(actor.bodyAsset ?? "", @"^mdl_chr_([a-z0-9]{4})-").Groups[1].Value;
                        Base role = originalTargets.FirstOrDefault(b => b.Id == id);
                        string label = role == null ? actor.name : role.Label;
                        var item = new Base { Id = id, Actor = actor, Head = role == null ? null : role.Head,
                            Body = role == null ? null : role.Body, Label = (++i).ToString("00") + "   " + label };
                        target.Items.Add(item);
                        if (previous != null && actor.Matches(previous.Actor)) target.SelectedItem = item;
                    }
                    if (actors.Length == 1) target.SelectedIndex = 0;
                }
                sceneKey = key;
            } finally { target.EndUpdate(); changingStage = false; }
        }
        UpdateActions();
    }

    void UpdateActions() {
        var item = Selected;
        int part = parts.SelectedIndex;
        Base selected = target.SelectedItem as Base;
        bool compatible = item != null && item.Ready &&
            ((part == 0 && item.card.face && item.card.hair) || part == 1 ||
             (part == 2 && item.card.face) || (part == 3 && item.card.hair));
        bool online = stage != null && stage.admitted && !stage.faulted;
        bool direct;
        string id = CardFor(item, out direct);
        bool source = !String.IsNullOrEmpty(id);
        bool hasActor = online && selected != null && selected.Actor != null &&
            stage.Candidates.Count(a => a.Matches(selected.Actor)) == 1;
        bool built = hasActor && stage.Built(selected.Actor);
        bool usable = built && !stage.playing && !stage.busy && !changingLook;
        save.Enabled = compatible && selected != null && selected.Body != null && !changingLook;
        restore.Enabled = usable;
        target.Enabled = parts.Enabled = !changingLook;
        more.Enabled = !changingLook;
        bool enable = !gameRunning && !enabledProfile && autoSync && gameRoot.Length > 0;
        canQueue = gameRunning && enabledProfile && stage != null && !stage.faulted &&
            !stage.admitted && compatible && source && autoSync;
        apply.Enabled = !changingLook && (enable || canQueue || waitingLook != null ||
            (gameRunning && stage == null && autoSync) || (usable && compatible && source));
        apply.Text = changingLook ? "处理中…" : waitingLook != null ? "取消等待" :
            canQueue ? "下场换人" : enable ? "启用换装" :
            !gameRunning ? "等待开场" : stage == null ? "重新连接" : !source ? "仅供预览" :
            !online || stage.Candidates.Length == 0 ? "等待舞台" :
            !hasActor ? "选择位置" : !built ? "人物加载中" :
            part == 0 ? "立即换人" : "应用到游戏";
        apply.AccessibleName = apply.Text;
        connection.ForeColor = usable ? UI.Accent : UI.Dim;
        connection.Text = !gameRunning ? (enabledProfile ? "换装已启用   ·   等待启动游戏" : "本地预览") :
            waitingLook != null ? (stage == null ? "正在重连舞台" : "等待单人 LIVE 开始") : stage == null ? "未连接游戏" :
            !online ? "已连接   ·   请进入拍摄或 LIVE" :
            stage.Candidates.Length == 0 ? "正在查找舞台人物" : !hasActor ? "请选择要替换的人物" :
            !built ? "请开始演出，等待模型加载" :
            (stage.in_live ? "LIVE" : "拍摄") + "   ·   " +
            (!source ? "请选择可用造型" : direct ? "演出卡" : "基础搭配");
    }

    async void PollStage(bool manual) {
        if (polling || changingLook || IsDisposed || Disposing) return;
        polling = true;
        try {
            gameRoot = ReadGameRoot();
            enabledProfile = gameRoot.Length > 0 && File.Exists(Path.Combine(gameRoot, "GakuLoader", "Plugins", "GakuActors.dll"));
            ReadLiveIndex();
            gameRunning = Running();
            if (!gameRunning || gameRoot.Length == 0) {
                SetActors(null);
                CheckNext(null);
                if (manual && gameRunning) feedback = status.Text = "缺少学园游戏目录，请检查衣橱配置";
                return;
            }
            var result = await Task.Run(delegate {
                using (var client = new GakuStageClient(gameRoot)) {
                    var state = client.Read(false);
                    if (state.admitted && (manual || state.Candidates.Length == 0)) state = client.Read(true);
                    return state;
                }
            });
            if (IsDisposed || Disposing || changingLook) return;
            SetActors(result);
            CheckNext(result);
            const string waiting = "请在游戏中进入偶像拍摄或 LIVE 演出";
            if (manual && !result.admitted) feedback = status.Text = waiting;
            else if (result.admitted && feedback == waiting) { feedback = ""; status.Text = Guide; }
        } catch (Exception ex) {
            if (IsDisposed || Disposing || changingLook) return;
            SetActors(null);
            CheckNext(null);
            if (manual) feedback = status.Text = ex.GetBaseException().Message;
        } finally { polling = false; }
    }


    void ShowOptions() {
        var options = new ContextMenuStrip { ShowImageMargin = false };
        options.Items.Add("刷新舞台人物", null, delegate { PollStage(true); });
        if (enabledProfile && gameRoot.Length > 0) {
            bool smooth = File.Exists(Path.Combine(gameRoot, "GakuActors", "stage-pass-fit-before.json"));
            var mode = options.Items.Add(smooth ? "闪耀色彩 · 恢复原始效果" : "闪耀色彩 · 开启流畅模式",
                null, delegate { SwitchHair(!smooth); });
            mode.Enabled = waitingLook == null;
            mode.ToolTipText = "流畅模式关闭额外的发丝碰撞和动态反光，部分高负载服装停用额外裙摆模拟。下次应用造型生效。";
        }
        bool direct;
        CardFor(Selected, out direct);
        var available = SourceLook(Selected);
        var generate = options.Items.Add(direct ? "当前演出卡已就绪" : "生成这套的演出卡", null,
            delegate { ConvertSelection(); });
        generate.Enabled = autoSync && !direct && available != null && available.Ready &&
            !available.retained && (worker == null || worker.HasExited);
        options.Items.Add("选择 SCSP 缓存目录…", null, delegate { SelectFolder(); });
        options.Items.Add("打开高级导播台", null, delegate { OpenDesktop(); });
        options.Items.Add(new ToolStripSeparator());
        options.Items.Add(enabledProfile ? "恢复原版汉化…" : "启用汉化和换装…", null,
            delegate { SwitchProfile(!enabledProfile); });
        options.Closed += delegate {
            if (IsHandleCreated && !IsDisposed && !Disposing) BeginInvoke(new Action(options.Dispose));
            else options.Dispose();
        };
        options.Show(more, 0, more.Height + size(4));
    }

    async void SwitchHair(bool smooth) {
        if (changingLook || waitingLook != null || !enabledProfile) return;
        changingLook = true;
        UpdateActions();
        try {
            var message = await Task.Run(() => Profile(smooth ? "smooth" : "original-hair", null));
            if (!IsDisposed && !Disposing) feedback = status.Text = message;
        } catch (Exception ex) {
            if (!IsDisposed && !Disposing) feedback = status.Text = ex.GetBaseException().Message;
        } finally {
            changingLook = false;
            if (!IsDisposed && !Disposing) UpdateActions();
        }
    }

    string Profile(string command, string card) {
        string python = Path.Combine(desktop, "runtime", "python.exe");
        string script = Path.Combine(root, "wardrobe", "actors_profile.py");
        if (!Verified(python, PythonHash) || !File.Exists(script))
            throw new InvalidDataException("请检查衣橱安装目录和 GakuActors 版本");
        if (command != "restore" && File.Exists(Path.Combine(root, "official-mode.txt")))
            throw new InvalidOperationException("换装只在本地模式启用，当前为官方账号模式");
        string args = "-I -B -X utf8 " + Q(script) + " " + Q(desktop) + " " + command;
        if (card != null) args += " --card " + Q(card);
        using (var job = Process.Start(new ProcessStartInfo(python, args) {
                WorkingDirectory = desktop, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8,
                WindowStyle = ProcessWindowStyle.Hidden })) {
            string output = job.StandardOutput.ReadToEnd().Trim();
            job.WaitForExit();
            if (job.ExitCode != 0) throw new InvalidOperationException(
                String.IsNullOrEmpty(output) ? "换装组件准备失败，请检查目录" : output);
            return output;
        }
    }

    async void ConvertSelection() {
        if (!autoSync || changingLook || Selected == null || !Selected.Ready) return;
        var look = Selected;
        changingLook = true;
        UpdateActions();
        feedback = status.Text = "正在生成并检查演出卡   " + look.Name;
        try {
            var source = SourceLook(look);
            if (source == null || source.retained) throw new InvalidDataException("请先同步完整的原始套装");
            var text = await Task.Run(() => Profile("convert", source.card.id));
            if (IsDisposed || Disposing) return;
            ReadLiveIndex();
            bool direct;
            CardFor(look, out direct);
            feedback = status.Text = direct ? text + "    " + look.Name : "已完成检查，请重新打开衣橱";
        } catch (Exception ex) {
            if (!IsDisposed) feedback = status.Text = ex.GetBaseException().Message;
        } finally {
            changingLook = false;
            if (!IsDisposed && !Disposing) UpdateActions();
        }
    }

    async void SwitchProfile(bool enable) {
        if (changingLook) return;
        if (Running()) {
            feedback = status.Text = "请先正常退出游戏，再切换汉化和换装。";
            return;
        }
        string prompt = enable ? "在本地模式启用汉化和换装？\n\n会先备份原汉化入口。可在「更多」中恢复。"
                               : "恢复启用前的汉化入口？\n\n会保留你的衣橱、搭配和游戏存档。";
        if (MessageBox.Show(this, prompt, "闪耀色彩衣橱", MessageBoxButtons.OKCancel,
                MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.OK) return;
        changingLook = true;
        UpdateActions();
        feedback = status.Text = "正在核对文件并备份…";
        try {
            var message = await Task.Run(() => Profile(enable ? "enable" : "restore", null));
            if (!IsDisposed) feedback = status.Text = message;
        } catch (Exception ex) {
            if (!IsDisposed) feedback = status.Text = ex.GetBaseException().Message;
        } finally {
            changingLook = false;
            if (!IsDisposed && !Disposing) { UpdateActions(); PollStage(false); }
        }
    }

    async void UseLook(bool revert, NextLook queued = null) {
        if (changingLook) return;
        if (waitingLook != null) {
            CancelNext("已取消下场换人");
            if (!revert) return;
        }
        if (canQueue && !revert && queued == null) { QueueNext(); return; }
        if (!revert && !gameRunning && !enabledProfile) { SwitchProfile(true); return; }
        var targetItem = target.SelectedItem as Base;
        var actor = targetItem == null ? null : targetItem.Actor;
        if (stage == null || actor == null) { PollStage(true); return; }
        if (!(revert ? restore.Enabled : apply.Enabled)) return;
        var look = Selected;
        int part = parts.SelectedIndex;
        var game = gameRoot;
        changingLook = true;
        UpdateActions();
        feedback = status.Text = revert ? "正在还原…" : "正在载入造型…";
        try {
            stage.EnsureReady(actor);
            ReadLiveIndex();
            bool direct;
            string id = CardFor(look, out direct);
            if (queued != null) { id = queued.Id; direct = queued.Direct; }
            if (!revert && String.IsNullOrEmpty(id)) throw new InvalidDataException("请先同步这套衣服");
            string label = revert ? "原造型" : look.Name;
            var result = await Task.Run(delegate {
                if (!revert && File.Exists(Path.Combine(root, "official-mode.txt")))
                    throw new InvalidOperationException("换装只在本地模式启用");
                int slots = revert ? 0 : queued != null ? queued.Slots : PrepareLook(ref id, part);
                using (var client = new GakuStageClient(game)) {
                    if (queued != null) return client.Apply(actor, id, part, false, slots, true);
                    return revert ? client.Apply(actor, "", 0, true) : client.Change(actor, id, part, slots);
                }
            });
            if (IsDisposed || Disposing) return;
            SetActors(result);
            bool done = revert ? GakuStageClient.Restored(result.notice) : GakuStageClient.Worn(result.notice);
            feedback = status.Text = done ? (revert ? "已还原原生造型" :
                "已应用   " + label + "   ·   " + parts.Text + (direct ? "" : "   ·   基础搭配")) :
                String.IsNullOrWhiteSpace(result.notice) ? "未收到结果，请查看游戏画面" : result.notice;
        } catch (Exception ex) {
            if (!IsDisposed) feedback = status.Text = ex.GetBaseException().Message;
        } finally {
            changingLook = false;
            if (!IsDisposed && !Disposing) UpdateActions();
        }
    }
}
