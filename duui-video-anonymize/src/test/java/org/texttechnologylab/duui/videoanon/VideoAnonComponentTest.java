package org.texttechnologylab.duui.videoanon;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Base64;

import org.apache.uima.fit.factory.JCasFactory;
import org.apache.uima.fit.util.JCasUtil;
import org.apache.uima.jcas.JCas;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.texttechnologylab.DockerUnifiedUIMAInterface.DUUIComposer;
import org.texttechnologylab.DockerUnifiedUIMAInterface.driver.DUUIRemoteDriver;
import org.texttechnologylab.DockerUnifiedUIMAInterface.lua.DUUILuaContext;
import org.texttechnologylab.annotation.type.Video;

/** Integration test against the duui-video-anonymize component as one DUUI service. */
class VideoAnonComponentTest {
    private static final String SERVICE_URL = System.getenv()
            .getOrDefault("DUUI_VIDEO_ANON_URL", "http://localhost:9714");

    @Test
    @EnabledIfEnvironmentVariable(named = "DUUI_RUN_INTEGRATION", matches = "true")
    void anonymizesVideoThroughSingleComponent() throws Exception {
        // Source: https://commons.wikimedia.org/wiki/File:%27We_have_to_give_the_Ukrainian_people_hope%27.webm
        byte[] inputBytes;
        try (var in = VideoAnonComponentTest.class.getResourceAsStream("/videos/hope.webm")) {
            assertNotNull(in, "Missing test video: /videos/hope.webm");
            inputBytes = in.readAllBytes();
        }

        DUUIComposer composer = new DUUIComposer()
                .withSkipVerification(true)
                .withLuaContext(new DUUILuaContext().withJsonLibrary());
        composer.addDriver(new DUUIRemoteDriver());
        composer.add(new DUUIRemoteDriver.Component(SERVICE_URL)
                .withName("video-anonymization")
                .withParameter("anon_type", "redact")
                .withParameter("redact_type", "black")
                .withParameter("language", "en")
                .withTargetView("output")
                .build().withTimeout(7200));

        try {
            JCas cas = JCasFactory.createJCas();
            cas.setDocumentText("video");
            cas.setDocumentLanguage("en");
            Video video = new Video(cas, 0, 5);
            video.setSrc(Base64.getEncoder().encodeToString(inputBytes));
            video.setMimetype("video/webm");
            video.addToIndexes();

            composer.run(cas);

            Video output = JCasUtil.selectSingle(cas.getView("output"), Video.class);
            assertEquals(0, output.getBegin());
            assertEquals(5, output.getEnd());
            assertEquals("video/mp4", output.getMimetype());
            assertTrue(output.getLength() > 0);
            assertTrue(output.getFps() > 0);

            byte[] result = Base64.getDecoder().decode(output.getSrc());
            assertTrue(result.length > 1000);
            String mp4 = new String(result, StandardCharsets.ISO_8859_1);
            assertEquals("ftyp", mp4.substring(4, 8));
            assertTrue(mp4.contains("avc1"), "Missing H.264 video track");
            assertTrue(mp4.contains("mp4a"), "Missing AAC audio track");

            Path destination = Path.of("target/test-output/video-anonymized.mp4");
            Files.createDirectories(destination.getParent());
            Files.write(destination, result);
        } finally {
            composer.shutdown();
        }
    }
}
