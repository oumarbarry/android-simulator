// Rewrites the classes layoutlib left empty so they call our code instead, and writes them to a folder
// that jvm/run.sh puts ahead of layoutlib on the classpath.
//
// layoutlib replaces the native methods of some framework classes with stubs that return nothing.
// Each method listed below gets a new body: pass every argument on to the method of the same name and
// signature in the target class, and return its result.
//
// Run by jvm/run.sh: java Patch.java <layoutlib.jar> <output folder>

import org.objectweb.asm.*;
import org.objectweb.asm.tree.*;

import java.nio.file.*;
import java.util.*;
import java.util.zip.ZipFile;

public class Patch {
    // framework class -> class that holds the real code
    static final Map<String, String> TARGETS = Map.of(
            "android/database/sqlite/SQLiteConnection", "dev/oumar/simulator/SqliteNatives",
            "android/database/CursorWindow", "dev/oumar/simulator/SqliteNatives$Cursor");

    public static void main(String[] args) throws Exception {
        Path out = Paths.get(args[1]);
        try (ZipFile jar = new ZipFile(args[0])) {
            for (var e : TARGETS.entrySet()) {
                byte[] b = jar.getInputStream(jar.getEntry(e.getKey() + ".class")).readAllBytes();
                ClassNode c = new ClassNode();
                new ClassReader(b).accept(c, 0);
                int n = 0;
                for (MethodNode m : c.methods) {
                    if (!m.name.startsWith("native") || (m.access & Opcodes.ACC_STATIC) == 0) continue;
                    InsnList code = new InsnList();
                    int slot = 0;
                    for (Type t : Type.getArgumentTypes(m.desc)) {
                        code.add(new VarInsnNode(t.getOpcode(Opcodes.ILOAD), slot));
                        slot += t.getSize();
                    }
                    code.add(new MethodInsnNode(Opcodes.INVOKESTATIC, e.getValue(), m.name, m.desc, false));
                    code.add(new InsnNode(Type.getReturnType(m.desc).getOpcode(Opcodes.IRETURN)));
                    m.instructions = code;
                    m.tryCatchBlocks.clear();
                    m.localVariables = null;
                    m.access &= ~Opcodes.ACC_NATIVE;
                    n++;
                }
                ClassWriter w = new ClassWriter(ClassWriter.COMPUTE_MAXS);
                c.accept(w);
                Path file = out.resolve(e.getKey() + ".class");
                Files.createDirectories(file.getParent());
                Files.write(file, w.toByteArray());
                System.err.println("patched " + e.getKey() + ": " + n + " methods");
            }
        }
    }
}
