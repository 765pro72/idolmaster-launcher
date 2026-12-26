// Independent client for the local, versioned GakuActors desktop interface.
// Only queries the current scene or changes the selected native actor's outfit.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using Microsoft.Win32.SafeHandles;

sealed class GakuStageClient : IDisposable
{
    const int MaxFrame = 16 * 1024 * 1024;
    readonly NamedPipeClientStream pipe;
    readonly int gameId;
    readonly JavaScriptSerializer codec = new JavaScriptSerializer { MaxJsonLength = MaxFrame, RecursionLimit = 36 };
    static readonly UTF8Encoding Utf8 = new UTF8Encoding(false, true);

    public sealed class Actor {
        public int instance { get; set; }
        public int scene { get; set; }
        public string unique { get; set; }
        public string name { get; set; }
        public string bodyAsset { get; set; }
        public bool owned { get; set; }
        public bool pose_supported { get; set; }
        public bool Eligible { get { return !owned && pose_supported && instance != 0 && scene != 0 &&
            !String.IsNullOrWhiteSpace(unique) && Utf8.GetByteCount(unique) <= 256; } }
        public bool Matches(Actor other) {
            return other != null && instance == other.instance && scene == other.scene && unique == other.unique;
        }
    }

    public sealed class LiveModel {
        public int instance { get; set; }
        public string status { get; set; }
        public bool Ready { get { return status == "已构建"; } }
    }

    public sealed class Scene {
        // Supplied by the verified pipe connection, never by a JSON field.
        internal int GameId;
        public int version { get; set; }
        public bool admitted { get; set; }
        public bool busy { get; set; }
        public bool playing { get; set; }
        public bool faulted { get; set; }
        public string notice { get; set; }
        public string active_scene_name { get; set; }
        public bool in_live { get; set; }
        public string prelive_model_status { get; set; }
        public LiveModel[] live_models { get; set; }
        public Actor[] actors { get; set; }
        public Actor[] Candidates { get { return (actors ?? new Actor[0]).Where(a => a != null && a.Eligible).ToArray(); } }
        public bool Built(Actor selected) {
            if (selected == null) return false;
            if (!in_live) return true;
            var models = (live_models ?? new LiveModel[0]).Where(m => m != null && m.instance == selected.instance).ToArray();
            return models.Length == 1 && models[0].Ready;
        }
        public bool SingleLiveReady {
            get {
                var people = Candidates;
                return admitted && in_live && !busy && !faulted && !playing && people.Length == 1 &&
                    live_models != null && live_models.Length == 1 && Built(people[0]);
            }
        }
        public void EnsureReady(Actor selected) {
            if (faulted || !admitted) throw new InvalidOperationException("当前场景不支持换装");
            if (playing || busy) throw new InvalidOperationException("请等动作结束再试");
            if (!Built(selected)) throw new InvalidOperationException("请先开始演出，等待人物加载完成");
            if (Candidates.Count(a => a.Matches(selected)) != 1)
                throw new InvalidOperationException("场景或人物已变化，请重新选择");
        }
    }

    public sealed class Reply {
        public int version { get; set; }
        public bool accepted { get; set; }
        public Scene snapshot { get; set; }
    }

    [DllImport("kernel32.dll", SetLastError=true)]
    static extern bool GetNamedPipeServerProcessId(SafePipeHandle handle, out uint processID);
    [DllImport("kernel32.dll", SetLastError=true)]
    static extern IntPtr OpenProcess(uint access, bool inherit, uint id);
    [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
    static extern bool QueryFullProcessImageName(IntPtr process, int flags, StringBuilder name, ref int size);
    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr handle);

    static bool SameGame(string root, uint pid) {
        IntPtr handle = OpenProcess(0x1000, false, pid); // PROCESS_QUERY_LIMITED_INFORMATION
        if (handle == IntPtr.Zero) return false;
        try {
            var path = new StringBuilder(32768);
            int size = path.Capacity;
            return QueryFullProcessImageName(handle, 0, path, ref size) &&
                String.Equals(Path.GetFullPath(Path.Combine(root, "gakumas.exe")), Path.GetFullPath(path.ToString()), StringComparison.OrdinalIgnoreCase);
        } finally { CloseHandle(handle); }
    }

    public GakuStageClient(string root) {
        if (String.IsNullOrWhiteSpace(root) || !File.Exists(Path.Combine(root,"gakumas.exe")))
            throw new InvalidOperationException("请先选择学园游戏目录");
        Process[] instances = Process.GetProcessesByName("gakumas");
        uint pid;
        try {
            if (instances.Length == 0) throw new InvalidOperationException("游戏未启动，可预览或保存搭配");
            if (instances.Length != 1) throw new InvalidOperationException("请只保留一个学园游戏窗口");
            gameId = instances[0].Id;
            pid = (uint)gameId;
        } finally { foreach (Process p in instances) p.Dispose(); }
        pipe = new NamedPipeClientStream(".", "GakuActors-v1-" + pid, PipeDirection.InOut, PipeOptions.Asynchronous,
            TokenImpersonationLevel.Identification);
        try {
            pipe.Connect(400);
            uint actual;
            if (!GetNamedPipeServerProcessId(pipe.SafePipeHandle, out actual) || actual != pid || !SameGame(root,pid))
                throw new InvalidOperationException("游戏路径与当前衣橱不匹配");
        } catch (TimeoutException) {
            pipe.Dispose();
            throw new InvalidOperationException("未连接，请确认已开启换装并关闭高级导播台");
        } catch { pipe.Dispose(); throw; }
    }

    public void Dispose() { pipe.Dispose(); }

    static async Task<byte[]> ReadExact(Stream stream, int length) {
        var bytes = new byte[length];
        for (int offset = 0; offset < length; ) {
            int n = await stream.ReadAsync(bytes, offset, length-offset).ConfigureAwait(false);
            if (n == 0) throw new EndOfStreamException("换装连接已断开");
            offset += n;
        }
        return bytes;
    }

    internal static async Task<byte[]> Frame(Stream stream, byte[] data) {
        if (data.Length < 1 || data.Length > 65536) throw new InvalidDataException("请求长度异常");
        await stream.WriteAsync(BitConverter.GetBytes(data.Length),0,4).ConfigureAwait(false);
        await stream.WriteAsync(data,0,data.Length).ConfigureAwait(false);
        int size = BitConverter.ToInt32(await ReadExact(stream, 4).ConfigureAwait(false),0);
        if (size < 1 || size > MaxFrame) throw new InvalidDataException("场景数据大小异常");
        return await ReadExact(stream, size).ConfigureAwait(false);
    }

    Scene Request(object request) {
        var transfer = Frame(pipe, Utf8.GetBytes(codec.Serialize(request)));
        using (var cancel = new CancellationTokenSource()) {
            var timer = Task.Delay(5000, cancel.Token);
            if (Task.WhenAny(transfer,timer).GetAwaiter().GetResult() != transfer) {
                pipe.Dispose();
                throw new TimeoutException("游戏响应超时，请查看人物后刷新");
            }
            cancel.Cancel();
        }
        var result = codec.Deserialize<Reply>(Utf8.GetString(transfer.GetAwaiter().GetResult()));
        if (result == null || result.version != 1 || result.snapshot == null || result.snapshot.version != 1)
            throw new InvalidDataException("换装组件版本不匹配");
        if (!result.accepted) throw new InvalidOperationException("游戏未接受操作，请重新选人");
        result.snapshot.GameId = gameId;
        return result.snapshot;
    }

    public Scene Read(bool scan) {
        var state = Request(new { version = 1, action = "snapshot" });
        if (scan && state.admitted && !state.busy && !state.playing && !state.faulted) {
            Request(new { version = 1, action = "scan" });
            Thread.Sleep(220);
            state = Read(false);
        }
        return state;
    }

    internal static int PartsMask(int part, int accessories = 0) {
        if ((accessories & ~15) != 0) throw new ArgumentOutOfRangeException("accessories");
        switch (part) {
            case 0: return 16 | 64 | 128 | accessories;
            case 1: return 16;
            case 2: return 64;
            case 3: return 128;
            default: throw new ArgumentOutOfRangeException("part");
        }
    }

    internal static object Outfit(Actor actor, string id, int part, int accessories = 0) {
        if (String.IsNullOrEmpty(id) || !Regex.IsMatch(id, @"\Arig_[0-9a-f]{1,16}\z"))
            throw new InvalidDataException("请先同步这套衣服");
        int mask = PartsMask(part, accessories);
        return new { version = 1, action = "wear_outfit", actor.instance, actor.scene, actor.unique,
            external_id = id, wear_mask = mask, headPermille = 1000,
            face_card = (mask & 64) != 0 ? id : "", hair_card = (mask & 128) != 0 ? id : "",
            accessory_cards = Enumerable.Range(0,4).Select(i => (mask & (1 << i)) != 0 ? id : "").ToArray() };
    }

    public static bool Worn(string message) {
        return message == "已应用拼装造型" || message == "已保留原生头部并应用外部身体和服饰";
    }
    public static bool Restored(string message) {
        return message == "已还原原生造型" || message == "当前人物没有外部搭配";
    }

    public Scene Change(Actor selected, string id, int part, int accessories = 0) {
        // v1 requires removing a previous overlay first. Never discard the current
        // one unless this particular actor explicitly reports an existing look.
        var result = Apply(selected,id,part,false,accessories);
        if (result.notice != "请先还原当前人物，再应用新组合") return result;
        result = Apply(selected,"",0,true);
        if (!Restored(result.notice)) return result;
        return Apply(selected,id,part,false,accessories);
    }

    public Scene Apply(Actor selected, string id, int part, bool restore, int accessories = 0, bool singleLive = false) {
        var before = Read(false);
        before.EnsureReady(selected);
        if (singleLive && !before.SingleLiveReady)
            throw new InvalidOperationException("场景变化，已取消下场换人");
        object command = restore ? (object)new { version = 1, action = "take_off", selected.instance, selected.scene, selected.unique }
            : Outfit(selected, id, part, accessories);
        Request(command);
        return WaitForLook(before, selected, singleLive, !restore && part == 0 ? 15000 : 5000, () => Read(false));
    }

    internal static Scene WaitForLook(Scene before, Actor selected, bool singleLive, int limitMs, Func<Scene> read) {
        // The v1 reply acknowledges the request before the meshes and
        // materials are ready. Keep polling the same actor without resending.
        var elapsed = Stopwatch.StartNew();
        Scene state;
        do {
            Thread.Sleep(175);
            state = read();
            if (state.GameId != before.GameId || state.in_live != before.in_live)
                throw new InvalidOperationException("游戏或场景已变化，请重新选择");
            if (state.faulted || !state.admitted) break;
        } while (elapsed.ElapsedMilliseconds < limitMs && (state.busy || state.notice == before.notice));
        state.EnsureReady(selected);
        if (singleLive && !state.SingleLiveReady)
            throw new InvalidOperationException("当前演出人物已变化，请重新选择");
        if (String.IsNullOrWhiteSpace(state.notice) || state.notice == before.notice)
            throw new InvalidOperationException("未收到新的换装结果，请先查看游戏画面");
        return state;
    }
}
