package io.avernet.agentscopeundercover;

/** An independent player decision engine, with cancellation scoped by BCN run id. */
public interface UndercoverPlayer extends AutoCloseable {
    String answer(String runId, PlayerTask task);

    void cancel(String runId);

    @Override
    void close();
}
