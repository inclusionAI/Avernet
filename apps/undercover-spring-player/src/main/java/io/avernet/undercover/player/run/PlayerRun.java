package io.avernet.undercover.player.run;

import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import reactor.core.Disposable;

public final class PlayerRun {

    private final String runId;
    private final String sessionKey;
    private final String sessionId;
    private final AtomicBoolean terminal = new AtomicBoolean();
    private final AtomicInteger seq = new AtomicInteger();
    private final AtomicReference<Disposable> stream = new AtomicReference<>();

    public PlayerRun(String runId, String sessionKey, String sessionId) {
        this.runId = runId;
        this.sessionKey = sessionKey;
        this.sessionId = sessionId;
    }

    public String runId() {
        return runId;
    }

    public String sessionKey() {
        return sessionKey;
    }

    public String sessionId() {
        return sessionId;
    }

    public boolean isTerminal() {
        return terminal.get();
    }

    boolean claimTerminal() {
        return terminal.compareAndSet(false, true);
    }

    public int nextTerminalSeq() {
        return seq.incrementAndGet();
    }

    public void setDisposable(Disposable disposable) {
        if (disposable == null) {
            return;
        }
        // 检查任务是否已经结束：如果 terminal 已经是 true（说明任务生命周期结束：œ被取消、超时或者正常发送完毕）
        if (terminal.get()) {
            // 中断流式输出，释放网络连接
            disposable.dispose();
            return;
        }
        if (!stream.compareAndSet(null, disposable)) {
            disposable.dispose();
            return;
        }
        if (terminal.get() && stream.compareAndSet(disposable, null)) {
            disposable.dispose();
        }
    }

    public void cancel() {
        Disposable disposable = stream.getAndSet(null);
        if (disposable != null) {
            disposable.dispose();
        }
    }
}
