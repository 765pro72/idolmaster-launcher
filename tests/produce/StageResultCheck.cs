// Compile alongside src/ui/GakuStageClient.cs with System.Web.Extensions.
// Synthetic snapshots only. This test never starts or contacts a game.
using System;
using Client = GakuStageClient;

static class StageResultCheck {
    static Client.Actor Actor(int id) {
        return new Client.Actor { instance=id, scene=9, unique="actor-" + id, pose_supported=true };
    }

    static Client.Scene Sample(string message) {
        return new Client.Scene {
            GameId=3, admitted=true, in_live=true, notice=message,
            actors=new[] { Actor(1) },
            live_models=new[] { new Client.LiveModel { instance=1, status="已构建" } }
        };
    }

    static void Reject(Client.Scene previous, Client.Scene current, string reason) {
        try {
            Client.WaitForLook(previous, Actor(1), true, 0, () => current);
        } catch (InvalidOperationException e) {
            if (e.Message.Contains(reason)) return;
            throw;
        }
        throw new Exception("Invalid snapshot accepted: "+reason);
    }

    public static void Main() {
        var before=Sample("已还原原生造型");
        var ready=Sample("已应用拼装造型");
        var pending=Sample(ready.notice);
        pending.busy=true;
        int reads=0;
        var result=Client.WaitForLook(before, Actor(1), true, 15000, delegate {
            ++reads;
            if (reads <= 12) return before;
            return reads == 13 ? pending : ready;
        });
        if (reads != 14 || !Client.Worn(result.notice)) throw new Exception("Slow outfit failed");
        var refused=Sample("搭配应用失败");
        if (Client.WaitForLook(before, Actor(1), true, 0, () => refused) != refused)
            throw new Exception("Missing rejection");
        Reject(before, before, "未收到");
        Reject(before, Sample(null), "未收到");
        Reject(before, pending, "请等");
        var wrong=Sample(ready.notice);
        wrong.actors[0].unique="someone else";
        Reject(before, wrong, "人物已变化");
        wrong=Sample(ready.notice);
        wrong.GameId++;
        Reject(before, wrong, "游戏或场景");
        wrong=Sample(ready.notice);
        wrong.in_live=false;
        Reject(before, wrong, "游戏或场景");
        wrong=Sample(ready.notice);
        wrong.actors=new[] { Actor(1), Actor(2) };
        Reject(before, wrong, "演出人物");
        wrong=Sample(ready.notice);
        wrong.faulted=true;
        Reject(before, wrong, "不支持");
        Console.WriteLine("Slow replies, rejections, freshness, actor and LIVE state checks passed.");
    }
}
