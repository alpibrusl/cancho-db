// SPDX-License-Identifier: EUPL-1.2
// Copyright (c) 2026 Alpibru S.L.
// What a GUI's JDBC metadata sends (docs/m3-engine.md 6ee 0): connect, the reads DBeaver and DataGrip make on connecting, then a schema browsed and each of
// its tables, then (6em) the rest of what a browser asks, the last calls on a second connection, (6eq) a routine's columns among them, then (6er) a third
// connection in pgJDBC's simple-protocol mode (`preferQueryMode=simple`), which writes each parameter into the text, then (6et) a statement prepared on the
// first connection, its text a parameter declared `varchar`, and (6ew) one with numerics. Run by tools/record_clients.sh, which reads the statements from PostgreSQL's log; each call is preceded by a statement of the recorder's own,
// `/* recorder: CALL */ select 1`, which names it there and is not part of the recording.
import java.sql.*;
import java.util.Properties;

public class RecordJdbc {
    static Statement mark;

    static void call(String what) throws SQLException {
        mark.execute("/* recorder: " + what + " */ select 1");
    }

    static void drain(ResultSet rs) throws SQLException {
        while (rs.next()) {
        }
        rs.close();
    }

    public static void main(String[] a) throws Exception {
        Properties p = new Properties();
        p.setProperty("user", "postgres");
        p.setProperty("ApplicationName", "recorder");
        try (Connection c = DriverManager.getConnection("jdbc:postgresql://127.0.0.1:" + a[0] + "/" + a[1], p)) {
            mark = c.createStatement();
            // the settings the startup message set, as the server reports them (the recorder's own read)
            try (ResultSet rs = mark.executeQuery("/* recorder: startup */ select name, setting from pg_settings where source = 'client' order by 1")) {
                while (rs.next()) {
                    System.out.println("startup " + rs.getString(1) + "=" + rs.getString(2));
                }
            }
            DatabaseMetaData md = c.getMetaData();
            call("connect: getAutoCommit, setAutoCommit, getTransactionIsolation, isReadOnly");
            c.getAutoCommit();
            c.setAutoCommit(true);
            c.getTransactionIsolation();
            c.isReadOnly();
            try (Statement s = c.createStatement()) {
                call("connect: version, current_schema, current_database");
                drain(s.executeQuery("select version()"));
                drain(s.executeQuery("select current_schema()"));
                drain(s.executeQuery("select current_database(), current_user, session_user"));
                for (String g : new String[] {"search_path", "server_version", "server_encoding", "client_encoding", "TimeZone", "DateStyle", "standard_conforming_strings", "transaction isolation level", "max_identifier_length"}) {
                    call("connect: SHOW " + g);
                    drain(s.executeQuery("SHOW " + g));
                }
            }
            call("getCatalogs");
            drain(md.getCatalogs());
            call("getSchemas");
            drain(md.getSchemas());
            call("getTableTypes");
            drain(md.getTableTypes());
            call("getTables(public, %, TABLE VIEW)");
            drain(md.getTables(null, "public", "%", new String[] {"TABLE", "VIEW"}));
            call("getTables(public, %, null)");
            drain(md.getTables(null, "public", "%", null));
            for (String t : new String[] {"gadget", "widget_part"}) {
                call("getColumns(public, " + t + ", %)");
                drain(md.getColumns(null, "public", t, "%"));
                call("getPrimaryKeys(public, " + t + ")");
                drain(md.getPrimaryKeys(null, "public", t));
                call("getIndexInfo(public, " + t + ")");
                drain(md.getIndexInfo(null, "public", t, false, true));
                call("getImportedKeys(public, " + t + ")");
                drain(md.getImportedKeys(null, "public", t));
                call("getExportedKeys(public, " + t + ")");
                drain(md.getExportedKeys(null, "public", t));
            }
            call("getTypeInfo");
            drain(md.getTypeInfo());
            call("getProcedures(public, %)");
            drain(md.getProcedures(null, "public", "%"));
            call("getFunctions(public, %)");
            drain(md.getFunctions(null, "public", "%"));
            // the rest a schema browser asks (6em): privileges, the best row identifier, the keywords, the default isolation, a name's length
            call("getTablePrivileges(public, %)");
            drain(md.getTablePrivileges(null, "public", "%"));
            call("getColumnPrivileges(public, gadget, %)");
            drain(md.getColumnPrivileges(null, "public", "gadget", "%"));
            call("getBestRowIdentifier(public, gadget)");
            drain(md.getBestRowIdentifier(null, "public", "gadget", DatabaseMetaData.bestRowSession, true));
            call("getSQLKeywords");
            md.getSQLKeywords();
            call("getDefaultTransactionIsolation");
            md.getDefaultTransactionIsolation();
            call("getMaxTableNameLength");
            md.getMaxTableNameLength();
            // a second connection, whose pgJDBC has met no type but its own: `getVersionColumns` looks `tid` up, and `getUDTs` names each type pgJDBC knows
            call("connect: a second connection");
            try (Connection c2 = DriverManager.getConnection("jdbc:postgresql://127.0.0.1:" + a[0] + "/" + a[1], p)) {
                mark = c2.createStatement();
                DatabaseMetaData md2 = c2.getMetaData();
                call("getVersionColumns(public, gadget)");
                drain(md2.getVersionColumns(null, "public", "gadget"));
                call("getUDTs(public, null)");
                drain(md2.getUDTs(null, "public", null, null));
                // (6eq) a routine's parameters and result: one statement for both, whatever the column's pattern (pgJDBC applies it to the rows itself)
                call("getProcedureColumns(public, %, %)");
                drain(md2.getProcedureColumns(null, "public", "%", "%"));
                call("getFunctionColumns(public, %, %)");
                drain(md2.getFunctionColumns(null, "public", "%", "%"));
            }
            // (6er) a third connection in the simple-protocol mode: the same calls, each parameter a literal in the text (`'` doubled, `E'...'` with a
            // backslash, an `int8` cast), and a statement prepared by the application, its parameters written so too
            mark = c.createStatement();
            call("connect: a third connection, preferQueryMode=simple");
            Properties ps = new Properties();
            ps.putAll(p);
            ps.setProperty("preferQueryMode", "simple");
            try (Connection c3 = DriverManager.getConnection("jdbc:postgresql://127.0.0.1:" + a[0] + "/" + a[1], ps)) {
                mark = c3.createStatement();
                DatabaseMetaData md3 = c3.getMetaData();
                call("simple: getSchemas(pub%)");
                drain(md3.getSchemas(null, "pub%"));
                call("simple: getTables(public, %, TABLE VIEW)");
                drain(md3.getTables(null, "public", "%", new String[] {"TABLE", "VIEW"}));
                call("simple: getColumns(public, gadget, %)");
                drain(md3.getColumns(null, "public", "gadget", "%"));
                call("simple: getPrimaryKeys(public, gadget)");
                drain(md3.getPrimaryKeys(null, "public", "gadget"));
                call("simple: getIndexInfo(public, widget_part)");
                drain(md3.getIndexInfo(null, "public", "widget_part", false, true));
                call("simple: getImportedKeys(public, widget_part)");
                drain(md3.getImportedKeys(null, "public", "widget_part"));
                call("simple: getExportedKeys(public, gadget)");
                drain(md3.getExportedKeys(null, "public", "gadget"));
                call("simple: getCrossReference(public, gadget, public, widget_part)");
                drain(md3.getCrossReference(null, "public", "gadget", null, "public", "widget_part"));
                call("simple: getTables(public, widget\\_part, null)");
                drain(md3.getTables(null, "public", "widget\\_part", null));
                call("simple: getTablePrivileges(public, it's%)");
                drain(md3.getTablePrivileges(null, "public", "it's%"));
                call("simple: getColumnPrivileges(public, gadget, %)");
                drain(md3.getColumnPrivileges(null, "public", "gadget", "%"));
                call("simple: getBestRowIdentifier(public, gadget)");
                drain(md3.getBestRowIdentifier(null, "public", "gadget", DatabaseMetaData.bestRowSession, true));
                call("simple: getVersionColumns(public, gadget)");
                drain(md3.getVersionColumns(null, "public", "gadget"));
                call("simple: getProcedures(public, %)");
                drain(md3.getProcedures(null, "public", "%"));
                call("simple: getFunctionColumns(public, %, %)");
                drain(md3.getFunctionColumns(null, "public", "%", "%"));
                call("simple: a prepared statement");
                try (PreparedStatement q = c3.prepareStatement("select name, weight from gadget where id = ? and name = ? and weight = ?")) {
                    q.setLong(1, 1);
                    q.setString(2, "it's");
                    q.setInt(3, 3);
                    drain(q.executeQuery());
                }
                call("simple: a prepared statement, a backslash");
                try (PreparedStatement q = c3.prepareStatement("select id from widget_part where label = ? and active = ?")) {
                    q.setString(1, "a\\b");
                    q.setBoolean(2, true);
                    drain(q.executeQuery());
                }
            }
            // (6et) by the extended protocol, pgJDBC's default: the same statement, its text declared `varchar` (`setString`)
            mark = c.createStatement();
            call("a prepared statement, setString");
            try (PreparedStatement q = c.prepareStatement("select name, weight from gadget where id = ? and name = ? and weight = ?")) {
                q.setLong(1, 1);
                q.setString(2, "it's");
                q.setInt(3, 3);
                drain(q.executeQuery());
            }
            // (6ew) numerics (`setBigDecimal`), declared `numeric` (1700) and sent in binary; the log gives their text, `2.5E+1` as `25`
            call("a prepared statement, setBigDecimal");
            try (PreparedStatement q = c.prepareStatement("select name, weight from gadget where id = ? and weight < ?")) {
                q.setBigDecimal(1, new java.math.BigDecimal("1"));
                q.setBigDecimal(2, new java.math.BigDecimal("2.5E+1"));
                drain(q.executeQuery());
            }
        }
    }
}
