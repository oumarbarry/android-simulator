package dev.oumar.simulator;

import android.database.CharArrayBuffer;
import android.database.sqlite.*;

import java.lang.foreign.*;
import java.lang.invoke.MethodHandle;
import java.nio.charset.StandardCharsets;
import java.util.*;

import static java.lang.foreign.ValueLayout.*;

// The native half of android.database.sqlite.SQLiteConnection and android.database.CursorWindow.
// On a phone it is C++ in libandroid_runtime; layoutlib leaves it empty. Here it calls the Mac's own
// libsqlite3 through Java's foreign function API. jvm/Patch.java points the framework's methods here.
public final class SqliteNatives {
    static final Linker C = Linker.nativeLinker();
    static final SymbolLookup LIB = SymbolLookup.libraryLookup("/usr/lib/libsqlite3.dylib", Arena.global());
    static final MemorySegment TRANSIENT = MemorySegment.ofAddress(-1); // SQLITE_TRANSIENT: sqlite copies the value

    static MethodHandle fn(String name, MemoryLayout ret, MemoryLayout... args) {
        var symbol = LIB.find(name).orElseThrow(() -> new UnsatisfiedLinkError(name));
        return C.downcallHandle(symbol, ret == null ? FunctionDescriptor.ofVoid(args) : FunctionDescriptor.of(ret, args));
    }

    static final MethodHandle OPEN = fn("sqlite3_open_v2", JAVA_INT, ADDRESS, ADDRESS, JAVA_INT, ADDRESS),
            CLOSE = fn("sqlite3_close_v2", JAVA_INT, ADDRESS),
            ERRMSG = fn("sqlite3_errmsg", ADDRESS, ADDRESS),
            BUSY = fn("sqlite3_busy_timeout", JAVA_INT, ADDRESS, JAVA_INT),
            PREPARE = fn("sqlite3_prepare_v2", JAVA_INT, ADDRESS, ADDRESS, JAVA_INT, ADDRESS, ADDRESS),
            FINALIZE = fn("sqlite3_finalize", JAVA_INT, ADDRESS),
            RESET = fn("sqlite3_reset", JAVA_INT, ADDRESS),
            CLEAR = fn("sqlite3_clear_bindings", JAVA_INT, ADDRESS),
            STEP = fn("sqlite3_step", JAVA_INT, ADDRESS),
            DB_HANDLE = fn("sqlite3_db_handle", ADDRESS, ADDRESS),
            PARAMS = fn("sqlite3_bind_parameter_count", JAVA_INT, ADDRESS),
            READONLY = fn("sqlite3_stmt_readonly", JAVA_INT, ADDRESS),
            COLUMNS = fn("sqlite3_column_count", JAVA_INT, ADDRESS),
            COLUMN_NAME = fn("sqlite3_column_name", ADDRESS, ADDRESS, JAVA_INT),
            BIND_NULL = fn("sqlite3_bind_null", JAVA_INT, ADDRESS, JAVA_INT),
            BIND_LONG = fn("sqlite3_bind_int64", JAVA_INT, ADDRESS, JAVA_INT, JAVA_LONG),
            BIND_DOUBLE = fn("sqlite3_bind_double", JAVA_INT, ADDRESS, JAVA_INT, JAVA_DOUBLE),
            BIND_TEXT = fn("sqlite3_bind_text", JAVA_INT, ADDRESS, JAVA_INT, ADDRESS, JAVA_INT, ADDRESS),
            BIND_BLOB = fn("sqlite3_bind_blob", JAVA_INT, ADDRESS, JAVA_INT, ADDRESS, JAVA_INT, ADDRESS),
            TYPE = fn("sqlite3_column_type", JAVA_INT, ADDRESS, JAVA_INT),
            COL_LONG = fn("sqlite3_column_int64", JAVA_LONG, ADDRESS, JAVA_INT),
            COL_DOUBLE = fn("sqlite3_column_double", JAVA_DOUBLE, ADDRESS, JAVA_INT),
            COL_TEXT = fn("sqlite3_column_text", ADDRESS, ADDRESS, JAVA_INT),
            COL_BLOB = fn("sqlite3_column_blob", ADDRESS, ADDRESS, JAVA_INT),
            COL_BYTES = fn("sqlite3_column_bytes", JAVA_INT, ADDRESS, JAVA_INT),
            CHANGES = fn("sqlite3_changes", JAVA_INT, ADDRESS),
            TOTAL_CHANGES = fn("sqlite3_total_changes", JAVA_INT, ADDRESS),
            LAST_ROWID = fn("sqlite3_last_insert_rowid", JAVA_LONG, ADDRESS);

    static final int OK = 0, ROW = 100, DONE = 101;

    static MemorySegment ptr(long p) { return MemorySegment.ofAddress(p); }

    static String cString(MemorySegment s) { return s.equals(MemorySegment.NULL) ? null : s.reinterpret(Long.MAX_VALUE).getString(0); }

    // Rethrows sqlite's error as the exception Android's native code would throw.
    static RuntimeException error(MemorySegment db, int rc) {
        String msg;
        try {
            msg = cString((MemorySegment) ERRMSG.invokeExact(db)) + " (code " + rc + ")";
        } catch (Throwable t) {
            msg = "sqlite error " + rc;
        }
        return switch (rc & 0xff) {
            case 19 -> new SQLiteConstraintException(msg);
            case 5, 6 -> new SQLiteDatabaseLockedException(msg);
            case 11, 26 -> new SQLiteDatabaseCorruptException(msg);
            case 13 -> new SQLiteFullException(msg);
            case 14 -> new SQLiteCantOpenDatabaseException(msg);
            default -> new SQLiteException(msg);
        };
    }

    static void check(MemorySegment db, int rc) {
        if (rc != OK) throw error(db, rc);
    }

    static MemorySegment db(long stmt) throws Throwable { return (MemorySegment) DB_HANDLE.invokeExact(ptr(stmt)); }

    static RuntimeException wrap(Throwable t) {
        if (t instanceof RuntimeException r) return r;
        if (t instanceof Error e) throw e;
        return new RuntimeException(t);
    }

    // ---------- SQLiteConnection

    static final int OPEN_READONLY = 0x1, CREATE_IF_NECESSARY = 0x10000000;

    public static long nativeOpen(String path, int flags, String label, boolean trace, boolean profile, int lookasideSize, int lookasideCount) {
        int sqliteFlags = (flags & CREATE_IF_NECESSARY) != 0 ? 0x2 | 0x4 : (flags & OPEN_READONLY) != 0 ? 0x1 : 0x2;
        try (Arena a = Arena.ofConfined()) {
            MemorySegment out = a.allocate(ADDRESS);
            int rc = (int) OPEN.invokeExact(a.allocateFrom(path), out, sqliteFlags, MemorySegment.NULL);
            MemorySegment db = out.get(ADDRESS, 0);
            if (rc != OK) {
                RuntimeException x = error(db, rc);
                int ignored = (int) CLOSE.invokeExact(db);
                throw x;
            }
            int ignored = (int) BUSY.invokeExact(db, 2500); // as Android does
            collation(db.address(), "UNICODE", "und");
            return db.address();
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    public static void nativeClose(long db, boolean fast) {
        try {
            int ignored = (int) CLOSE.invokeExact(ptr(db));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    // ponytail: custom SQL functions are not registered; add when an app needs them.
    public static void nativeRegisterCustomScalarFunction(long db, String name, java.util.function.UnaryOperator<String> f) {}
    public static void nativeRegisterCustomAggregateFunction(long db, String name, java.util.function.BinaryOperator<String> f) {}

    // Android sorts text with the "LOCALIZED" (user's language) and "UNICODE" collations.
    static final MethodHandle COLLATION = fn("sqlite3_create_collation_v2", JAVA_INT, ADDRESS, ADDRESS, JAVA_INT, ADDRESS, ADDRESS, ADDRESS);
    static final Map<String, MemorySegment> comparers = new HashMap<>();

    public static int compare(java.text.Collator collator, int n1, MemorySegment s1, int n2, MemorySegment s2) {
        return Integer.signum(collator.compare(new String(s1.reinterpret(n1).toArray(JAVA_BYTE), StandardCharsets.UTF_8),
                new String(s2.reinterpret(n2).toArray(JAVA_BYTE), StandardCharsets.UTF_8)));
    }

    static synchronized MemorySegment comparer(String locale) throws Exception {
        MemorySegment stub = comparers.get(locale);
        if (stub != null) return stub;
        var collator = java.text.Collator.getInstance(Locale.forLanguageTag(locale.replace('_', '-')));
        collator.setStrength(java.text.Collator.SECONDARY);
        var target = java.lang.invoke.MethodHandles.lookup().findStatic(SqliteNatives.class, "compare",
                java.lang.invoke.MethodType.methodType(int.class, java.text.Collator.class, int.class, MemorySegment.class, int.class, MemorySegment.class));
        // sqlite calls compare(void *arg, int n1, const void *s1, int n2, const void *s2); arg is unused
        var handle = java.lang.invoke.MethodHandles.dropArguments(target.bindTo(collator), 0, MemorySegment.class);
        stub = C.upcallStub(handle, FunctionDescriptor.of(JAVA_INT, ADDRESS, JAVA_INT, ADDRESS, JAVA_INT, ADDRESS), Arena.global());
        comparers.put(locale, stub);
        return stub;
    }

    static void collation(long db, String name, String locale) {
        try (Arena a = Arena.ofConfined()) {
            check(ptr(db), (int) COLLATION.invokeExact(ptr(db), a.allocateFrom(name), 1 /* UTF-8 */, MemorySegment.NULL,
                    comparer(locale), MemorySegment.NULL));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    public static void nativeRegisterLocalizedCollators(long db, String locale) { collation(db, "LOCALIZED", locale); }

    public static long nativePrepareStatement(long db, String sql) {
        try (Arena a = Arena.ofConfined()) {
            MemorySegment out = a.allocate(ADDRESS);
            int rc = (int) PREPARE.invokeExact(ptr(db), a.allocateFrom(sql), -1, out, MemorySegment.NULL);
            check(ptr(db), rc);
            MemorySegment stmt = out.get(ADDRESS, 0);
            if (stmt.equals(MemorySegment.NULL)) throw new SQLiteException("empty statement: " + sql);
            return stmt.address();
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    public static void nativeFinalizeStatement(long db, long stmt) {
        try {
            int ignored = (int) FINALIZE.invokeExact(ptr(stmt));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    public static int nativeGetParameterCount(long db, long stmt) { return call(() -> (int) PARAMS.invokeExact(ptr(stmt))); }
    public static boolean nativeIsReadOnly(long db, long stmt) { return call(() -> (int) READONLY.invokeExact(ptr(stmt))) != 0; }
    public static boolean nativeUpdatesTempOnly(long db, long stmt) { return false; }
    public static int nativeGetColumnCount(long db, long stmt) { return call(() -> (int) COLUMNS.invokeExact(ptr(stmt))); }

    public static String nativeGetColumnName(long db, long stmt, int i) {
        try {
            return cString((MemorySegment) COLUMN_NAME.invokeExact(ptr(stmt), i));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    // Android numbers parameters from 1, like sqlite.
    public static void nativeBindNull(long db, long stmt, int i) { bind(db, call(() -> (int) BIND_NULL.invokeExact(ptr(stmt), i))); }
    public static void nativeBindLong(long db, long stmt, int i, long v) { bind(db, call(() -> (int) BIND_LONG.invokeExact(ptr(stmt), i, v))); }
    public static void nativeBindDouble(long db, long stmt, int i, double v) { bind(db, call(() -> (int) BIND_DOUBLE.invokeExact(ptr(stmt), i, v))); }

    public static void nativeBindString(long db, long stmt, int i, String v) {
        byte[] b = v.getBytes(StandardCharsets.UTF_8);
        try (Arena a = Arena.ofConfined()) {
            MemorySegment s = a.allocate(Math.max(1, b.length));
            MemorySegment.copy(b, 0, s, JAVA_BYTE, 0, b.length);
            bind(db, (int) BIND_TEXT.invokeExact(ptr(stmt), i, s, b.length, TRANSIENT));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    public static void nativeBindBlob(long db, long stmt, int i, byte[] v) {
        try (Arena a = Arena.ofConfined()) {
            MemorySegment s = a.allocate(Math.max(1, v.length));
            MemorySegment.copy(v, 0, s, JAVA_BYTE, 0, v.length);
            bind(db, (int) BIND_BLOB.invokeExact(ptr(stmt), i, s, v.length, TRANSIENT));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    static void bind(long db, int rc) { check(ptr(db), rc); }

    public static void nativeResetStatementAndClearBindings(long db, long stmt) {
        try {
            int ignored = (int) RESET.invokeExact(ptr(stmt));
            ignored = (int) CLEAR.invokeExact(ptr(stmt));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    // Runs the statement to its end; returns the last step result.
    static int stepAll(long db, long stmt) {
        try {
            int rc;
            while ((rc = (int) STEP.invokeExact(ptr(stmt))) == ROW) {}
            if (rc != DONE) throw error(ptr(db), rc);
            return rc;
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    // One step: true if it gave a row.
    static boolean stepOnce(long db, long stmt) {
        try {
            int rc = (int) STEP.invokeExact(ptr(stmt));
            if (rc != ROW && rc != DONE) throw error(ptr(db), rc);
            return rc == ROW;
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    public static void nativeExecute(long db, long stmt, boolean isPragma) { stepAll(db, stmt); }

    public static long nativeExecuteForLong(long db, long stmt) {
        if (!stepOnce(db, stmt)) return -1;
        try {
            return (long) COL_LONG.invokeExact(ptr(stmt), 0);
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    public static String nativeExecuteForString(long db, long stmt) {
        return stepOnce(db, stmt) ? text(stmt, 0) : null;
    }

    public static int nativeExecuteForBlobFileDescriptor(long db, long stmt) { return -1; }

    public static int nativeExecuteForChangedRowCount(long db, long stmt) {
        stepAll(db, stmt);
        return call(() -> (int) CHANGES.invokeExact(ptr(db)));
    }

    public static long nativeExecuteForLastInsertedRowId(long db, long stmt) {
        stepAll(db, stmt);
        if (call(() -> (int) CHANGES.invokeExact(ptr(db))) <= 0) return -1;
        try {
            return (long) LAST_ROWID.invokeExact(ptr(db));
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    static String text(long stmt, int i) {
        try {
            MemorySegment p = (MemorySegment) COL_TEXT.invokeExact(ptr(stmt), i);
            if (p.equals(MemorySegment.NULL)) return null;
            int n = (int) COL_BYTES.invokeExact(ptr(stmt), i);
            return new String(p.reinterpret(n).toArray(JAVA_BYTE), StandardCharsets.UTF_8);
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    // Fills a cursor window with the rows from startPos on. Returns startPos in the high 32 bits and the
    // number of rows in the low ones, as Android's native code does.
    // ponytail: the window has no size limit here, so every row from startPos fits in one go.
    public static long nativeExecuteForCursorWindow(long db, long stmt, long window, int startPos, int requiredPos, boolean countAllRows) {
        Cursor.Window w = Cursor.get(window);
        w.rows.clear();
        int columns = nativeGetColumnCount(db, stmt);
        w.columns = columns;
        int total = 0;
        try {
            while (stepOnce(db, stmt)) {
                if (total++ < startPos) continue;
                Object[] row = new Object[columns];
                for (int i = 0; i < columns; i++) {
                    int type = (int) TYPE.invokeExact(ptr(stmt), i);
                    row[i] = switch (type) {
                        case 1 -> (Object) (long) COL_LONG.invokeExact(ptr(stmt), i);
                        case 2 -> (Object) (double) COL_DOUBLE.invokeExact(ptr(stmt), i);
                        case 3 -> text(stmt, i);
                        case 4 -> {
                            MemorySegment p = (MemorySegment) COL_BLOB.invokeExact(ptr(stmt), i);
                            int n = (int) COL_BYTES.invokeExact(ptr(stmt), i);
                            yield n == 0 ? new byte[0] : p.reinterpret(n).toArray(JAVA_BYTE);
                        }
                        default -> null;
                    };
                }
                w.rows.add(row);
            }
            int ignored = (int) RESET.invokeExact(ptr(stmt));
        } catch (Throwable t) {
            throw wrap(t);
        }
        return ((long) startPos << 32) | (total & 0xFFFFFFFFL);
    }

    public static int nativeGetDbLookaside(long db) { return 0; }
    public static void nativeCancel(long db) {}
    public static void nativeResetCancel(long db, boolean cancelable) {}
    public static int nativeLastInsertRowId(long db) { return (int) call(() -> (long) LAST_ROWID.invokeExact(ptr(db))).longValue(); }
    public static long nativeChanges(long db) { return call(() -> (int) CHANGES.invokeExact(ptr(db))); }
    public static long nativeTotalChanges(long db) { return call(() -> (int) TOTAL_CHANGES.invokeExact(ptr(db))); }
    public static String[] nativeGetDbConfig(long db) { return new String[0]; }

    interface Native<T> { T run() throws Throwable; }

    static <T> T call(Native<T> f) {
        try {
            return f.run();
        } catch (Throwable t) {
            throw wrap(t);
        }
    }

    // ---------- CursorWindow: rows kept in Java

    public static final class Cursor {
        static final class Window {
            final String name;
            int columns;
            final List<Object[]> rows = new ArrayList<>();
            Window(String name) { this.name = name; }
        }

        static final Map<Long, Window> windows = new HashMap<>();
        static long next = 1;

        static synchronized Window get(long id) {
            Window w = windows.get(id);
            if (w == null) throw new IllegalStateException("no cursor window " + id);
            return w;
        }

        public static synchronized long nativeCreate(String name, int size) {
            windows.put(next, new Window(name));
            return next++;
        }

        public static long nativeCreateFromParcel(android.os.Parcel p) { throw new UnsupportedOperationException("CursorWindow from a Parcel"); }
        public static void nativeWriteToParcel(long w, android.os.Parcel p) { throw new UnsupportedOperationException("CursorWindow to a Parcel"); }
        public static synchronized void nativeDispose(long w) { windows.remove(w); }
        public static String nativeGetName(long w) { return get(w).name; }
        public static void nativeClear(long w) { Window x = get(w); x.rows.clear(); x.columns = 0; }
        public static int nativeGetNumRows(long w) { return get(w).rows.size(); }

        public static boolean nativeSetNumColumns(long w, int n) {
            Window x = get(w);
            if (!x.rows.isEmpty() && x.columns != n) return false;
            x.columns = n;
            return true;
        }

        public static boolean nativeAllocRow(long w) { Window x = get(w); x.rows.add(new Object[x.columns]); return true; }
        public static void nativeFreeLastRow(long w) { Window x = get(w); if (!x.rows.isEmpty()) x.rows.remove(x.rows.size() - 1); }

        static Object cell(long w, int row, int col) {
            Window x = get(w);
            if (row < 0 || row >= x.rows.size() || col < 0 || col >= x.columns)
                throw new IllegalStateException("cell " + row + "," + col + " outside the window");
            return x.rows.get(row)[col];
        }

        static boolean put(long w, int row, int col, Object v) {
            Window x = get(w);
            if (row < 0 || row >= x.rows.size() || col < 0 || col >= x.columns) return false;
            x.rows.get(row)[col] = v;
            return true;
        }

        // android.database.Cursor field types
        public static int nativeGetType(long w, int row, int col) {
            Object v = cell(w, row, col);
            return v == null ? 0 : v instanceof Long ? 1 : v instanceof Double ? 2 : v instanceof String ? 3 : 4;
        }

        public static byte[] nativeGetBlob(long w, int row, int col) {
            Object v = cell(w, row, col);
            if (v == null || v instanceof byte[]) return (byte[]) v;
            if (v instanceof String s) return s.getBytes(StandardCharsets.UTF_8);
            throw new android.database.sqlite.SQLiteException("INTEGER or FLOAT data cannot be read as a BLOB");
        }

        public static String nativeGetString(long w, int row, int col) {
            Object v = cell(w, row, col);
            if (v == null || v instanceof String) return (String) v;
            if (v instanceof byte[]) throw new android.database.sqlite.SQLiteException("BLOB data cannot be read as a string");
            return v.toString();
        }

        public static void nativeCopyStringToBuffer(long w, int row, int col, CharArrayBuffer buffer) {
            String s = nativeGetString(w, row, col);
            char[] chars = s == null ? new char[0] : s.toCharArray();
            if (buffer.data == null || buffer.data.length < chars.length) buffer.data = chars;
            else System.arraycopy(chars, 0, buffer.data, 0, chars.length);
            buffer.sizeCopied = chars.length;
        }

        public static long nativeGetLong(long w, int row, int col) {
            Object v = cell(w, row, col);
            if (v == null) return 0;
            if (v instanceof Long l) return l;
            if (v instanceof Double d) return d.longValue();
            if (v instanceof String s) {
                try {
                    return Long.parseLong(s.trim());
                } catch (NumberFormatException e) {
                    return 0;
                }
            }
            throw new android.database.sqlite.SQLiteException("BLOB data cannot be read as a long");
        }

        public static double nativeGetDouble(long w, int row, int col) {
            Object v = cell(w, row, col);
            if (v == null) return 0;
            if (v instanceof Long l) return l;
            if (v instanceof Double d) return d;
            if (v instanceof String s) {
                try {
                    return Double.parseDouble(s.trim());
                } catch (NumberFormatException e) {
                    return 0;
                }
            }
            throw new android.database.sqlite.SQLiteException("BLOB data cannot be read as a double");
        }

        public static boolean nativePutBlob(long w, byte[] v, int row, int col) { return put(w, row, col, v.clone()); }
        public static boolean nativePutString(long w, String v, int row, int col) { return put(w, row, col, v); }
        public static boolean nativePutLong(long w, long v, int row, int col) { return put(w, row, col, v); }
        public static boolean nativePutDouble(long w, double v, int row, int col) { return put(w, row, col, v); }
        public static boolean nativePutNull(long w, int row, int col) { return put(w, row, col, null); }
    }
}
