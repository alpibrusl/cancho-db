// SPDX-License-Identifier: EUPL-1.2
// Copyright (c) 2026 Alpibru S.L.
// pgJDBC against the engine's server (docs/m3-engine.md 6eh, tests/engine_session.py): connect as a GUI does, list the catalogs, run a plain select.
import java.sql.*;
import java.util.Properties;

public class JdbcConnect {
    public static void main(String[] a) throws Exception {
        Properties p = new Properties();
        p.setProperty("user", "postgres");
        try (Connection c = DriverManager.getConnection("jdbc:postgresql://127.0.0.1:" + a[0] + "/" + a[1], p)) {
            System.out.println("connected");
            try (ResultSet rs = c.getMetaData().getCatalogs()) {
                while (rs.next()) {
                    System.out.println("catalog " + rs.getString(1));
                }
            }
            try (Statement s = c.createStatement(); ResultSet rs = s.executeQuery("select 1 + 1 as two")) {
                while (rs.next()) {
                    System.out.println("select " + rs.getInt(1));
                }
            }
        }
    }
}
