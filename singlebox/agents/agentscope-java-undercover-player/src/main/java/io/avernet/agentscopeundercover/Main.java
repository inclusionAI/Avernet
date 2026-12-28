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
        if (args.length == 1 && args[0].equals("--check-model")) {
            checkModel(brain);
            return;
        }
        if (args.length != 0) {
            System.err.println("Usage: java -jar agentscope-java-undercover-player.jar [--check-model]");
            System.exit(2);
            return;
        }
        Runtime.getRuntime().addShutdownHook(new Thread(brain::close, "agentscope-player-shutdown"));
        new BcnConnection(settings, brain).run();
    }

    private static void checkModel(PlayerBrain brain) {
        try (brain) {
            PlayerTask speech = new PlayerTask(PlayerTask.Kind.SPEECH, "smoke-speech",
                    "你是2号，你的词是【雨伞】。第1轮发言：描述至少适用于4种东西，不超过25字，不泄露词。",
                    "{\"history\":[]}", "", 2, "雨伞", 25, java.util.List.of(), true);
            PlayerTask vote = new PlayerTask(PlayerTask.Kind.VOTE, "smoke-vote",
                    "你是2号。可以投：1号、3号；不能投自己。只根据公开发言选较可疑的一位。",
                    "{\"history\":[{\"speeches\":{\"1\":\"像下雨时会用到\",\"3\":\"睡前经常放在手边\"}}]}",
                    "", 2, "雨伞", 10, java.util.List.of(1, 3), false);
            String speechAnswer = brain.answer("smoke-speech", speech);
            String voteAnswer = brain.answer("smoke-vote", vote);
            System.out.println("DeepSeek speech check passed: " + speechAnswer);
            System.out.println("DeepSeek vote check passed: " + voteAnswer);
        } catch (RuntimeException error) {
            System.err.println("DeepSeek smoke check failed (" + error.getClass().getSimpleName() + ").");
            System.exit(1);
        }
    }
}
