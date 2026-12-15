// SPDX-License-Identifier: EUPL-1.2
// Copyright (c) 2026 Alpibru S.L.
// pgJDBC's metadata as a GUI's schema browser reads it (docs/m3-engine.md 6ei, 6ej, 6el, 6em, 6eq, tests/engine_jdbcmeta.py): invented tables made, then getSchemas,
// getTables, getColumns, getPrimaryKeys, getIndexInfo, getImportedKeys, getExportedKeys, getCrossReference, getProcedures, getFunctions, getProcedureColumns,
// getFunctionColumns, getTablePrivileges, getColumnPrivileges, getBestRowIdentifier, getVersionColumns, getUDTs (before getTypeInfo and after it, when its text names every type), the values of
// getSQLKeywords, getDefaultTransactionIsolation and getMaxTableNameLength, and getTypeInfo, each ResultSet
// printed whole (its columns' labels and type names, then every value as getString gives it). The same program against PostgreSQL 16.15 and the engine's server prints the same text.
// java -cp postgresql-42.7.15.jar JdbcMeta.java PORT DATABASE [ddl]
import java.sql.*;
import java.util.Properties;

public class JdbcMeta {
    static final String[] DDL = {
        "create table depot (id bigint primary key, label text not null unique, qty integer default 0, note text)",
        "create table crate (k integer primary key, depot_id bigint references depot (id) on delete cascade, made timestamptz default now(), "
            + "flag boolean, small smallint not null, body json)",
        "create index crate_flag on crate (flag)",
        "create unique index crate_two on crate (small, k)",
        "create table \"Mixed\" (\"Key\" text primary key, ref integer references crate (k) on delete set null, t timestamp)",
        "create table plank (a integer primary key, b text default 'it''s')",
        "create table reel (id serial primary key, n integer)",
        "create table \"Tally\" (\"Id\" bigserial primary key, w text)",
        "create table nib (id integer primary key, s smallserial)",
        "create table line (k integer primary key)",
        "create table seqd (id integer generated always as identity primary key, n integer)",
        "create table bay (id integer primary key, depot_id bigint references depot on delete set null, crate_k integer references crate (k) "
            + "on update no action on delete no action)",
        "create table bay_a (id integer primary key, dep bigint references depot (id))",
        "create table \"Slot\" (\"No\" integer primary key, \"Bay\" integer references bay_a (id) on delete cascade)",
    };

    static void print(String what, ResultSet rs) throws SQLException {
        System.out.println("== " + what);
        ResultSetMetaData md = rs.getMetaData();
        StringBuilder h = new StringBuilder();
        for (int i = 1; i <= md.getColumnCount(); i++) {
            h.append(i > 1 ? " | " : "").append(md.getColumnLabel(i)).append(':').append(md.getColumnTypeName(i));
        }
        System.out.println(h);
        while (rs.next()) {
            StringBuilder r = new StringBuilder();
            for (int i = 1; i <= md.getColumnCount(); i++) {
                r.append(i > 1 ? " | " : "").append(rs.getString(i));
            }
            System.out.println(r);
        }
        rs.close();
    }

    public static void main(String[] a) throws Exception {
        Properties p = new Properties();
        p.setProperty("user", "postgres");
        try (Connection c = DriverManager.getConnection("jdbc:postgresql://127.0.0.1:" + a[0] + "/" + a[1], p)) {
            if (a.length > 2 && a[2].equals("ddl")) {
                try (Statement s = c.createStatement()) {
                    for (String d : DDL) {
                        s.execute(d);
                    }
                }
            }
            DatabaseMetaData m = c.getMetaData();
            print("getSchemas", m.getSchemas());
            print("getTables(public, %, TABLE VIEW)", m.getTables(null, "public", "%", new String[] {"TABLE", "VIEW"}));
            print("getTables(public, %, null)", m.getTables(null, "public", "%", null));
            print("getTables(public, cr%, null)", m.getTables(null, "public", "cr%", null));
            for (String t : new String[] {"depot", "crate", "Mixed", "plank", "reel", "Tally", "nib", "seqd", "bay", "bay_a", "Slot", "nothing"}) {
                print("getColumns(public, " + t + ", %)", m.getColumns(null, "public", t, "%"));
                print("getPrimaryKeys(public, " + t + ")", m.getPrimaryKeys(null, "public", t));
                print("getIndexInfo(public, " + t + ", false)", m.getIndexInfo(null, "public", t, false, true));
                print("getImportedKeys(public, " + t + ")", m.getImportedKeys(null, "public", t));
                print("getExportedKeys(public, " + t + ")", m.getExportedKeys(null, "public", t));
            }
            // the referenced table's schema and name, then the referencing table's (null: any)
            String[][] cross = {{"public", "depot", "public", "crate"}, {"public", "depot", "public", "bay"}, {"public", "crate", "public", "depot"},
                {"public", "bay_a", "public", "Slot"}, {null, "depot", null, null}, {null, null, null, "bay"}, {"public", null, "public", null}, {"", "", "", ""}};
            for (String[] x : cross) {
                print("getCrossReference(" + x[0] + ", " + x[1] + ", " + x[2] + ", " + x[3] + ")", m.getCrossReference(null, x[0], x[1], null, x[2], x[3]));
            }
            print("getColumns(public, %, l%)", m.getColumns(null, "public", "%", "l%"));
            print("getProcedures(public, %)", m.getProcedures(null, "public", "%"));
            print("getFunctions(public, %)", m.getFunctions(null, "public", "%"));
            // (6eq) a routine's columns: the engine has no routine
            print("getProcedureColumns(public, %, %)", m.getProcedureColumns(null, "public", "%", "%"));
            print("getProcedureColumns(public, x%, null)", m.getProcedureColumns(null, "public", "x%", null));
            print("getFunctionColumns(public, %, %)", m.getFunctionColumns(null, "public", "%", "%"));
            print("getFunctionColumns(PUBLIC, null, c)", m.getFunctionColumns(null, "PUBLIC", null, "c"));
            print("getTablePrivileges(public, %)", m.getTablePrivileges(null, "public", "%"));
            print("getTablePrivileges(public, cr%)", m.getTablePrivileges(null, "public", "cr%"));
            for (String t : new String[] {"depot", "crate", "Mixed", "nothing"}) {
                print("getColumnPrivileges(public, " + t + ", %)", m.getColumnPrivileges(null, "public", t, "%"));
                print("getBestRowIdentifier(public, " + t + ", session)", m.getBestRowIdentifier(null, "public", t, DatabaseMetaData.bestRowSession, true));
                print("getVersionColumns(public, " + t + ")", m.getVersionColumns(null, "public", t));
            }
            print("getBestRowIdentifier(null, crate, temporary)", m.getBestRowIdentifier(null, null, "crate", DatabaseMetaData.bestRowTemporary, false));
            print("getUDTs(public, null)", m.getUDTs(null, "public", null, null));
            print("getUDTs(null, null)", m.getUDTs(null, null, null, null));
            print("getUDTs(null, %_number, DISTINCT)", m.getUDTs(null, null, "%_number", new int[] {Types.DISTINCT}));
            print("getUDTs(null, information_schema.c%, STRUCT DISTINCT)", m.getUDTs(null, null, "information_schema.c%", new int[] {Types.STRUCT, Types.DISTINCT}));
            System.out.println("== getSQLKeywords\n" + m.getSQLKeywords());
            System.out.println("== getDefaultTransactionIsolation\n" + m.getDefaultTransactionIsolation());
            System.out.println("== getMaxTableNameLength\n" + m.getMaxTableNameLength() + " " + m.getMaxColumnNameLength() + " " + m.getMaxSchemaNameLength());
            print("getTypeInfo", m.getTypeInfo());
            print("getUDTs(null, null) after getTypeInfo", m.getUDTs(null, null, null, null));
        }
    }
}
