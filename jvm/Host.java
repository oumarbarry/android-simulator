// Renders an APK screen with the real Android framework (layoutlib from Android Studio)
// running on the Mac's JVM. First step: inflate one layout of the APK into a PNG.
//
// Run: jvm/run.sh sample/hello.apk main out.png              one layout
//      jvm/run.sh sample/hello.apk --run out.png tap 700 330  the app itself, then a tap

import com.android.ide.common.rendering.api.*;
import com.android.ide.common.resources.*;
import com.android.ide.common.resources.configuration.FolderConfiguration;
import com.android.layoutlib.bridge.Bridge;
import com.android.resources.*;
import com.android.resources.aar.FrameworkResourceRepository;
import com.android.tools.apk.analyzer.BinaryXmlParser;
import com.android.tools.res.apk.ApkResourceRepository;
import com.google.common.collect.Table;
import com.google.devrel.gmscore.tools.apk.arsc.PackageChunk;
import com.google.devrel.gmscore.tools.apk.arsc.ResourceFile;
import com.google.devrel.gmscore.tools.apk.arsc.ResourceTableChunk;
import com.google.devrel.gmscore.tools.apk.arsc.TypeChunk;
import org.kxml2.io.KXmlParser;

import javax.imageio.ImageIO;
import java.io.*;
import java.nio.file.*;
import java.util.*;
import java.util.zip.ZipFile;

public class Host {
    static final String DATA = "/Applications/Android Studio.app/Contents/plugins/design-tools/resources/layoutlib/data";

    // ---------- resource ids of the APK, read from resources.arsc

    static final Map<Integer, ResourceReference> appIds = new HashMap<>();
    static final Map<ResourceReference, Integer> appRefs = new HashMap<>();
    static int nextId = 0x7f7f0000; // ids the layout asks for that the APK does not have

    static void readIds(byte[] arsc, ResourceNamespace ns) {
        ResourceTableChunk table = (ResourceTableChunk) new ResourceFile(arsc).getChunks().get(0);
        for (PackageChunk pkg : table.getPackages())
            for (TypeChunk type : pkg.getTypeChunks())
                for (Map.Entry<Integer, TypeChunk.Entry> e : type.getEntries().entrySet()) {
                    int id = (pkg.getId() << 24) | (type.getId() << 16) | e.getKey();
                    ResourceType rt = ResourceType.fromXmlValue(type.getTypeName());
                    if (rt == null) continue;
                    ResourceReference ref = new ResourceReference(ns, rt, e.getValue().key());
                    appIds.put(id, ref);
                    appRefs.put(ref, id);
                }
    }

    static ResourceReference resolveId(int id) {
        ResourceReference ref = appIds.get(id);
        return ref != null ? ref : Bridge.resolveResourceId(id);
    }

    // ---------- the APK's binary XML, turned back into text XML layoutlib can read

    static class LayoutParser extends KXmlParser implements ILayoutPullParser {
        final ResourceNamespace ns;

        LayoutParser(byte[] binaryXml, ResourceNamespace ns) throws Exception {
            this(ns, BinaryXmlParser.decodeXml(binaryXml, id -> {
                ResourceReference ref = resolveId(id);
                if (ref == null) return null;
                return "@" + (ref.getNamespace() == ResourceNamespace.ANDROID ? "android:" : "")
                        + ref.getResourceType().getName() + "/" + ref.getName();
            }));
        }

        LayoutParser(ResourceNamespace ns, byte[] text) throws Exception {
            this.ns = ns;
            setFeature(FEATURE_PROCESS_NAMESPACES, true);
            setInput(new ByteArrayInputStream(text), "UTF-8");
        }

        public Object getViewCookie() { return null; }
        public ResourceNamespace getLayoutNamespace() { return ns; }
    }

    // ---------- the only files the host reads: the APK and the framework's resources

    static final int MAX_ENTRY = 64 << 20;
    static Path frameworkRes;
    static ZipFile apkZip, frameworkZip;

    static byte[] read(ZipFile zip, String entry) throws IOException {
        java.util.zip.ZipEntry e = zip.getEntry(entry);
        if (e == null) throw new FileNotFoundException(entry);
        try (InputStream in = zip.getInputStream(e)) {
            byte[] b = in.readNBytes(MAX_ENTRY + 1); // bounded, whatever size the zip announces
            if (b.length > MAX_ENTRY) throw new IOException(entry + " is too large");
            return b;
        }
    }

    // Paths look like "apk://app.apk!/res/x.xml" or "jar:///.../framework_res.jar!/res/x.xml".
    // Anything else, a bare file path included, is refused.
    static byte[] open(String path) throws IOException {
        int bang = path.indexOf("!/");
        if (bang < 0) throw new FileNotFoundException("refused: " + path);
        String archive = path.substring(0, bang), entry = path.substring(bang + 2);
        if (archive.startsWith("apk:")) return read(apkZip, entry);
        Path file = Paths.get(archive.replaceFirst("^jar:(//)?", ""));
        if (Files.exists(file) && file.toRealPath().equals(frameworkRes.toRealPath())) return read(frameworkZip, entry);
        throw new FileNotFoundException("refused: " + path);
    }

    // ---------- the app's own code: DEX converted to JVM classes by dex2jar, run on the real framework
    //
    // WARNING: this runs the APK's code with the rights of your user, like any program. Only run APKs you trust.

    static ClassLoader appLoader;
    static String activityName;
    static Shim activity;

    // Converts every classes*.dex of the APK; the first definition of a class wins, as on Android.
    static Map<String, byte[]> convert(ZipFile apk) throws IOException {
        Map<String, byte[]> classes = new HashMap<>();
        for (int i = 1; apk.getEntry(i == 1 ? "classes.dex" : "classes" + i + ".dex") != null; i++) {
            ByteArrayOutputStream jar = new ByteArrayOutputStream();
            com.googlecode.d2j.dex.Dex2jar.from(read(apk, i == 1 ? "classes.dex" : "classes" + i + ".dex"))
                    .skipDebug(false).doTranslate(jar);
            // In memory, dex2jar writes [int length][class name][int length][class file], one pair per class.
            var in = new DataInputStream(new ByteArrayInputStream(jar.toByteArray()));
            while (in.available() > 0) {
                String name = new String(in.readNBytes(in.readInt()), "UTF-8");
                classes.putIfAbsent(name + ".class", in.readNBytes(in.readInt()));
            }
        }
        return classes;
    }

    // Loads the converted classes. android.app.Activity is swapped for Shim: the framework's Activity
    // needs the whole system server (window manager, activity manager) that does not run here.
    static class AppLoader extends ClassLoader {
        final Map<String, byte[]> classes;
        final org.objectweb.asm.commons.Remapper swap = new org.objectweb.asm.commons.SimpleRemapper(org.objectweb.asm.Opcodes.ASM9,
                Map.of("android/app/Activity", Shim.class.getName().replace('.', '/')));

        AppLoader(Map<String, byte[]> classes) {
            super(Host.class.getClassLoader());
            this.classes = classes;
        }

        protected Class<?> findClass(String name) throws ClassNotFoundException {
            byte[] b = classes.get(name.replace('.', '/') + ".class");
            if (b == null) throw new ClassNotFoundException(name);
            var w = new org.objectweb.asm.ClassWriter(0);
            new org.objectweb.asm.ClassReader(b).accept(new org.objectweb.asm.commons.ClassRemapper(w, swap), 0);
            byte[] out = w.toByteArray();
            return defineClass(name, out, 0, out.length);
        }
    }

    // What the app's activities extend instead of android.app.Activity.
    // ponytail: only what the sample calls; each missing method shows up as a NoSuchMethodError naming it.
    public static class Shim extends android.view.ContextThemeWrapper {
        android.widget.FrameLayout content;

        void attach(android.content.Context base, android.widget.FrameLayout content) {
            attachBaseContext(base);
            this.content = content;
        }

        protected void onCreate(android.os.Bundle state) {}
        protected void onStart() {}
        protected void onResume() {}
        protected void onPause() {}
        protected void onStop() {}
        protected void onDestroy() {}

        public void setContentView(int layout) {
            content.removeAllViews();
            android.view.LayoutInflater.from(this).inflate(layout, content, true);
        }

        public void setContentView(android.view.View view) {
            content.removeAllViews();
            content.addView(view);
        }

        public <T extends android.view.View> T findViewById(int id) { return content.findViewById(id); }
        public android.content.Intent getIntent() { return new android.content.Intent(android.content.Intent.ACTION_MAIN); }
        public void runOnUiThread(Runnable r) { r.run(); }
        public void finish() {}
    }

    // The one view layoutlib inflates: it starts the activity and holds what it shows.
    static final String SCREEN = "dev.oumar.simulator.Screen";
    static final byte[] SCREEN_XML = ("<" + SCREEN + " xmlns:android=\"http://schemas.android.com/apk/res/android\""
            + " android:layout_width=\"match_parent\" android:layout_height=\"match_parent\"/>").getBytes();

    static class Screen extends android.widget.FrameLayout {
        Screen(android.content.Context context, android.util.AttributeSet attrs) throws Exception {
            super(context, attrs);
            activity = (Shim) appLoader.loadClass(activityName).getDeclaredConstructor().newInstance();
            activity.attach(context, this);
            activity.onCreate(null);
            activity.onStart();
            activity.onResume();
        }
    }

    // Every text the screen shows, in order: what jvm/test.sh checks.
    static List<String> texts(android.view.View v) {
        List<String> out = new ArrayList<>();
        if (v instanceof android.widget.TextView t) out.add(t.getText().toString());
        if (v instanceof android.view.ViewGroup g)
            for (int i = 0; i < g.getChildCount(); i++) out.addAll(texts(g.getChildAt(i)));
        return out;
    }

    // The launcher activity: the one whose intent filter has action MAIN.
    // ponytail: regex on the decoded manifest, like sdk().
    static String launcher(String manifest) {
        var pkg = java.util.regex.Pattern.compile("package=\"([^\"]+)\"").matcher(manifest);
        String p = pkg.find() ? pkg.group(1) : "";
        var m = java.util.regex.Pattern.compile("<activity\\b[^>]*?android:name=\"([^\"]+)\"[\\s\\S]*?</activity>").matcher(manifest);
        while (m.find())
            if (m.group().contains("android.intent.action.MAIN"))
                return m.group(1).startsWith(".") ? p + m.group(1) : m.group(1).contains(".") ? m.group(1) : p + "." + m.group(1);
        return null;
    }

    // ---------- what layoutlib asks the host: classes, ids, layouts

    static class Callback extends LayoutlibCallback {
        final ResourceNamespace ns;

        Callback(ResourceNamespace ns) { this.ns = ns; }

        // A layout names its view classes: only View subclasses are created, and a class is
        // checked before its static code runs.
        public Object loadView(String name, Class[] sig, Object[] args) throws Exception {
            if (name.equals(SCREEN)) return new Screen((android.content.Context) args[0], (android.util.AttributeSet) args[1]);
            Class<?> c = Class.forName(name, false, appLoader != null ? appLoader : Host.class.getClassLoader());
            if (!android.view.View.class.isAssignableFrom(c)) throw new ClassNotFoundException(name + " is not a View");
            return c.getConstructor(sig).newInstance(args);
        }

        // Classes the framework looks up by name (custom views of the app, among others).
        public Class<?> findClass(String name) throws ClassNotFoundException {
            if (appLoader == null) throw new ClassNotFoundException(name);
            return appLoader.loadClass(name);
        }

        public ResourceReference resolveResourceId(int id) { return appIds.get(id); }

        public int getOrGenerateResourceId(ResourceReference ref) {
            return appRefs.computeIfAbsent(ref, r -> {
                int id = nextId++;
                appIds.put(id, r);
                return id;
            });
        }

        public ILayoutPullParser getParser(ResourceValue value) {
            try {
                return new LayoutParser(open(value.getValue()), ns);
            } catch (Exception e) {
                System.err.println("layout not readable: " + value + " " + e);
                return null;
            }
        }

        public AdapterBinding getAdapterBinding(Object viewObject, Map<String, String> attrs) { return null; }
        public ActionBarCallback getActionBarCallback() { return new ActionBarCallback(); }
        public org.xmlpull.v1.XmlPullParser createXmlParserForPsiFile(String fileName) { return null; }
        // Framework XML files (interpolators, drawables, menus) live inside framework_res.jar.
        public org.xmlpull.v1.XmlPullParser createXmlParserForFile(String fileName) {
            try {
                InputStream in = new ByteArrayInputStream(open(fileName));
                KXmlParser parser = new KXmlParser();
                parser.setFeature(KXmlParser.FEATURE_PROCESS_NAMESPACES, true);
                parser.setInput(in, null);
                return parser;
            } catch (Exception e) {
                System.err.println("xml not readable: " + fileName + " " + e);
                return null;
            }
        }
        public org.xmlpull.v1.XmlPullParser createXmlParser() { return new KXmlParser(); }
        public String getApplicationId() { return ns.getPackageName(); }
        public String getResourcePackage() { return ns.getPackageName(); }
    }

    // Files the framework opens directly, like the 9-patch PNGs of its widgets.
    static class Assets extends AssetRepository {
        public boolean isSupported() { return true; }

        public InputStream openNonAsset(int cookie, String path, int mode) throws IOException {
            return new ByteArrayInputStream(open(path));
        }

        public boolean isFileResource(String path) { return path.contains("!/"); }
    }

    static final ILayoutLog LOG = new ILayoutLog() {
        public void warning(String tag, String message, Object viewCookie, Object data) { System.err.println("warn " + tag + ": " + message); }
        public void fidelityWarning(String tag, String message, Throwable t, Object viewCookie, Object data) { System.err.println("fidelity " + tag + ": " + message); }
        public void error(String tag, String message, Object viewCookie, Object data) { System.err.println("error " + tag + ": " + message); }
        public void error(String tag, String message, Throwable t, Object viewCookie, Object data) {
            System.err.println("error " + tag + ": " + message);
            if (t != null) t.printStackTrace();
        }
    };

    // ponytail: regex on the decoded manifest; a real XML read if a manifest ever fools it.
    static int sdk(String manifest, String attr, int fallback) {
        var m = java.util.regex.Pattern.compile(attr + "=\"(\\d{1,3})\"").matcher(manifest);
        return m.find() ? Integer.parseInt(m.group(1)) : fallback;
    }

    public static void main(String[] args) throws Exception {
        String apkPath = args[0], layout = args[1], out = args[2];
        Path data = Paths.get(DATA);

        // 1. The framework's own resources (themes, styles, drawables of Android 17).
        frameworkRes = data.resolve("framework_res.jar");
        frameworkZip = new ZipFile(frameworkRes.toFile());
        FrameworkResourceRepository framework = FrameworkResourceRepository.create(frameworkRes, Set.of(), null, false);

        // 2. Boot layoutlib: native graphics (Skia), fonts, ICU, keyboard.
        Properties props = new Properties();
        try (Reader r = Files.newBufferedReader(data.resolve("../build.prop"))) { props.load(r); }
        Map<String, String> platform = new HashMap<>();
        props.forEach((k, v) -> platform.put((String) k, (String) v));
        Map<String, Map<String, Integer>> enums = new HashMap<>();
        for (ResourceItem item : framework.getResources(ResourceNamespace.ANDROID, ResourceType.ATTR).values())
            if (item.getResourceValue() instanceof AttrResourceValue attr && !attr.getAttributeValues().isEmpty())
                enums.put(item.getName(), attr.getAttributeValues());
        String icu = Files.list(data.resolve("icu")).filter(p -> p.toString().endsWith(".dat")).findFirst().orElseThrow().toString();
        Bridge bridge = new Bridge();
        if (!bridge.init(platform, data.resolve("fonts").toFile(), data.resolve("mac-arm/lib64").toString(), icu,
                data.resolve("hyphen-data").toString(), new String[]{data.resolve("keyboards/Generic.kcm").toString()}, enums, LOG))
            throw new IllegalStateException("layoutlib did not start");

        // 3. The APK's resources and ids.
        ZipFile apk = apkZip = new ZipFile(apkPath);
        // ApkResourceRepository reads the APK on its own: refuse oversized entries before it does.
        // ponytail: trusts the sizes the zip announces for that one read; ours are bounded in read().
        for (var e : Collections.list(apk.entries()))
            if (e.getSize() < 0 || e.getSize() > MAX_ENTRY) throw new IOException(e.getName() + " is too large");
        ApkResourceRepository app = new ApkResourceRepository(apkPath, Host::resolveId);
        ResourceNamespace ns = app.getNamespaces().iterator().next();
        readIds(read(apk, "resources.arsc"), ns);
        System.err.println("app namespace: " + ns + ", ids: " + appIds.size());

        // 4. Resolve every resource for a phone configuration, with a Material theme.
        FolderConfiguration config = FolderConfiguration.getConfigForQualifierString("en-port-xxhdpi-v37");
        Map<ResourceNamespace, Map<ResourceType, ResourceValueMap>> all = new HashMap<>();
        for (ResourceRepository repo : List.of(framework, app)) {
            Table<ResourceNamespace, ResourceType, ResourceValueMap> t = ResourceRepositoryUtil.getConfiguredResources(repo, config);
            for (ResourceNamespace n : t.rowKeySet()) all.computeIfAbsent(n, k -> new EnumMap<>(ResourceType.class)).putAll(t.row(n));
        }
        ResourceResolver resolver = ResourceResolver.create(all,
                ResourceReference.style(ResourceNamespace.ANDROID, "Theme.Material.Light.NoActionBar"));

        // The SDK the app targets decides real behaviour, such as drawing under the status bar from 35 on.
        String manifest = new String(BinaryXmlParser.decodeXml(read(apk, "AndroidManifest.xml"), id -> null), "UTF-8");
        int minSdk = sdk(manifest, "minSdkVersion", 1), targetSdk = sdk(manifest, "targetSdkVersion", minSdk);
        System.err.println("minSdk " + minSdk + ", targetSdk " + targetSdk);

        // 5. Inflate one layout, or start the app's launcher activity (--run).
        Callback callback = new Callback(ns);
        ILayoutPullParser parser;
        if (layout.equals("--run")) {
            activityName = launcher(manifest);
            if (activityName == null) throw new IllegalStateException("no launcher activity in the manifest");
            Map<String, byte[]> classes = convert(apk);
            System.err.println("activity " + activityName + ", classes: " + classes.size());
            appLoader = new AppLoader(classes);
            parser = new LayoutParser(ns, SCREEN_XML);
        } else {
            // The resource table picks the right file for this configuration (res/layout-v1/... for instance).
            ResourceValue layoutValue = resolver.getUnresolvedResource(new ResourceReference(ns, ResourceType.LAYOUT, layout));
            System.err.println("layout file: " + layoutValue.getValue());
            parser = callback.getParser(layoutValue);
        }
        HardwareConfig hw = new HardwareConfig(1080, 2400, Density.XXHIGH, 420f, 420f,
                ScreenSize.NORMAL, ScreenOrientation.PORTRAIT, ScreenRound.NOTROUND, false);
        SessionParams params = new SessionParams(parser, SessionParams.RenderingMode.NORMAL, new Object(),
                hw, resolver, callback, minSdk, targetSdk, LOG,
                // layoutlib draws under the bars when the simulated device is Android 15 (35) or later, but real
                // Android does it only for apps that target 35+. ponytail: simulate 34 for older targets.
                targetSdk >= 35 ? 37 : 34);
        params.setLocale("en");
        params.setAssetRepository(new Assets());
        RenderSession session = bridge.createSession(params);
        Result result = session.getResult();
        if (!result.isSuccess()) {
            System.err.println("render failed: " + result.getErrorMessage());
            if (result.getException() != null) result.getException().printStackTrace();
            System.exit(1);
        }
        result = session.render();
        if (!result.isSuccess()) System.err.println("render: " + result.getErrorMessage());
        ImageIO.write(session.getRecyclableImage().getCopy(), "png", new File(out));
        System.err.println("wrote " + out);
        if (activity != null) System.out.println("texts: " + texts(activity.content));

        // Then "tap X Y" pairs, in screen pixels: each one is pressed, released, and drawn to out-N.png.
        for (int i = 3, n = 1; i + 2 < args.length + 0 && args[i].equals("tap"); i += 3, n++) {
            int x = Integer.parseInt(args[i + 1]), y = Integer.parseInt(args[i + 2]);
            session.triggerTouchEvent(RenderSession.TouchEventType.PRESS, x, y);
            session.triggerTouchEvent(RenderSession.TouchEventType.RELEASE, x, y);
            session.executeCallbacks(System.nanoTime()); // runs what the tap posted, the click listener among it
            result = session.render();
            if (!result.isSuccess()) System.err.println("render: " + result.getErrorMessage());
            String file = out.replaceFirst("(\\.png)?$", "-" + n + ".png");
            ImageIO.write(session.getRecyclableImage().getCopy(), "png", new File(file));
            System.err.println("tap " + x + "," + y + " -> " + file);
            System.out.println("texts: " + texts(activity.content));
        }
        session.dispose();
        bridge.dispose();
        System.exit(0); // layoutlib leaves an AsyncTask thread running
    }
}
