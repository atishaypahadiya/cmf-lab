import com.android.apksig.ApkSigner;
import com.android.apksig.ApkVerifier;
import java.io.File;
import java.io.FileInputStream;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.X509Certificate;
import java.util.List;

class Sign {
    public static void main(String[] args) throws Exception {
        File unsigned = new File(args[0]), signed = new File(args[1]);
        char[] password = "android".toCharArray();
        KeyStore store = KeyStore.getInstance("PKCS12");
        try (FileInputStream in = new FileInputStream(args[2])) {
            store.load(in, password);
        }
        ApkSigner.SignerConfig signer = new ApkSigner.SignerConfig.Builder("app",
                (PrivateKey) store.getKey("app", password),
                List.of((X509Certificate) store.getCertificate("app"))).build();
        new ApkSigner.Builder(List.of(signer)).setInputApk(unsigned).setOutputApk(signed).build().sign();
        ApkVerifier.Result result = new ApkVerifier.Builder(signed).build().verify();
        if (!result.isVerified()) {
            throw new IllegalStateException("signature does not verify: " + result.getErrors());
        }
    }
}
