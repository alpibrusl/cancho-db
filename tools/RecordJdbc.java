// SPDX-License-Identifier: EUPL-1.2
// Copyright (c) 2026 Alpibru S.L.
// What a GUI's JDBC metadata sends (docs/m3-engine.md 6ee 0): connect, the reads DBeaver and DataGrip make on connecting, then a schema browsed and each of
// its tables, then (6em) the rest of what a browser asks, the last calls on a second connection, (6eq) a routine's columns among them. Run by tools/record_clients.sh, which reads the statements from PostgreSQL's log; each call is preceded by a statement of the recorder's own,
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
        }
    }
}
