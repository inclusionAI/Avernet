package io.avernet.agentscopeundercover;

/** Application composition root. */
public final class Main {
    private Main() {}

    public static void main(String[] args) throws InterruptedException {
        Settings settings;
        try {
            settings = Settings.fromEnvironment();
        } catch (RuntimeException error) {
            System.err.println("Player configuration failed: " + error.getMessage());
            System.exit(2);
            return;
        }

        PlayerBrain brain = new PlayerBrain(settings);
        Runtime.getRuntime().addShutdownHook(new Thread(brain::close, "agentscope-player-shutdown"));
        new BcnConnection(settings, brain).run();
    }
}
