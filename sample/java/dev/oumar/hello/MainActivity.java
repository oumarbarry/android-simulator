package dev.oumar.hello;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;

public class MainActivity extends Activity {
    private int clicks;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.main);
        final TextView title = findViewById(R.id.title);
        final EditText name = findViewById(R.id.name);
        Button go = findViewById(R.id.go);

        go.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                clicks++;
                String who = name.getText().toString().trim();
                if (who.isEmpty()) {
                    who = "toi";
                }
                title.setText(greeting(who, clicks));
            }
        });
        findViewById(R.id.cancel).setOnClickListener(v -> {
            clicks = 0;
            name.setText("");
            title.setText(R.string.title);
        });
    }

    static String greeting(String who, int times) {
        String s = "Salut " + who;
        for (int i = 1; i < times; i++) {
            s += " !";
        }
        return s;
    }
}
