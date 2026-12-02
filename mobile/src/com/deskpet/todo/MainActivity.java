package com.deskpet.todo;

import android.Manifest;
import android.app.Activity;
import android.app.AlarmManager;
import android.app.AlertDialog;
import android.app.DatePickerDialog;
import android.app.NotificationManager;
import android.app.TimePickerDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.text.InputType;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.DatePicker;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.TimePicker;
import android.widget.Toast;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.Collections;
import java.util.Comparator;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * Two pages behind a left rail: 写计划 (capture) and 看计划 (the list).
 * Every control sits at the top; nothing lives at the bottom of the screen.
 */
public class MainActivity extends Activity {
    private static final int REQ_SPEECH = 101;
    private static final int REQ_NOTIFY = 102;
    private static final int REQ_MIC = 103;

    private static final int BG = 0xFFF4FAFD;
    private static final int CARD = 0xFFFFFFFF;
    private static final int TEXT = 0xFF143364;
    private static final int SUB = 0xFF6B8299;
    private static final int MUTED = 0xFF9FB4C4;
    private static final int ACCENT = 0xFF35C9D0;
    private static final int ACCENT_DARK = 0xFF1F8FA5;
    private static final int BORDER = 0xFFDCEBF4;
    private static final int CHIP = 0xFFEAF6FB;
    private static final int RAIL = 0xFFE3F2F9;
    private static final int WARN = 0xFFB77900;
    private static final int OVERDUE = 0xFFD03A47;
    private static final long UPCOMING_MS = 30L * 60 * 1000;

    private static final String[] PRIO_NAMES = {"最重要", "重要", "普通", "次要", "最低"};
    private static final int[] PRIO_COLORS = {
            0xFFD03A47, 0xFFE07B39, 0xFFB77900, 0xFF35C9D0, 0xFF93A9BB};

    private Store store;
    private TextView status;
    private TextView counter;
    private TextView section;
    private TextView emptyView;
    private ListView listView;
    private TaskAdapter adapter;

    private EditText input;
    private Button micButton;
    private SpeechRecognizer recognizer;
    private boolean listening = false;
    private boolean pendingVoice = false;
    private final TextView[] prioChips = new TextView[5];
    private Button timeButton;
    private Button addButton;
    private Button cancelButton;

    private LinearLayout drawerWrite;
    private LinearLayout drawerView;
    private LinearLayout drawer;
    private View scrim;
    private View composePane;
    private View listPane;
    private int page = 0;

    private int prio = 3;
    private long dueAt = 0L;
    private String editingId = null;
    private String lastSig = "";
    private boolean resumed = false;
    private final Handler handler = new Handler(Looper.getMainLooper());

    private final class PollTask implements Runnable {
        @Override
        public void run() {
            if (!resumed) return;
            sync(false);
            handler.postDelayed(this, 10000);
        }
    }

    private final Runnable poller = new PollTask();

    // ------------------------------------------------------------- lifecycle

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        store = new Store(this);
        try {
            getWindow().setStatusBarColor(0xFF132A56);
        } catch (Exception ignored) {
            // very old ROMs
        }
        Notify.ensureChannels(this);
        try {
            setContentView(buildRoot());
        } catch (Throwable failure) {
            setContentView(buildFallback(failure));
        }
        Sync.schedulePeriodic(this);
        Alarms.rescheduleAll(this, true);
        askNotificationPermission();
        refresh();
        Notify.updateOngoing(this);
        sync(false);
        handler.postDelayed(new Runnable() {
            @Override
            public void run() {
                askForMissingPermissions();
            }
        }, 800);
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        refreshIfChanged();
        Notify.updateOngoing(this);
        sync(false);
        handler.postDelayed(poller, 10000);
    }

    @Override
    public void onBackPressed() {
        if (drawer != null && drawer.getVisibility() == View.VISIBLE) {
            closeDrawer();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        handler.removeCallbacks(poller);
    }

    // ------------------------------------------------------------------ ui

    private View buildRoot() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(BG);
        applyInsets(root);

        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(14), 0, dp(14), dp(8));
        root.addView(content, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        content.addView(buildHeader(), new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        status = new TextView(this);
        status.setTextSize(11);
        status.setTextColor(SUB);
        status.setSingleLine(true);
        status.setEllipsize(TextUtils.TruncateAt.END);
        status.setPadding(0, dp(3), 0, dp(10));
        content.addView(status, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        FrameLayout host = new FrameLayout(this);
        content.addView(host, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        composePane = buildComposePane();
        listPane = buildListPane();
        host.addView(composePane, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP));
        host.addView(listPane, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        scrim = new View(this);
        scrim.setBackgroundColor(0x66000000);
        scrim.setVisibility(View.GONE);
        root.addView(scrim, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        scrim.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                closeDrawer();
            }
        });

        drawer = buildDrawer();
        FrameLayout.LayoutParams dlp = new FrameLayout.LayoutParams(
                dp(232), ViewGroup.LayoutParams.MATCH_PARENT);
        dlp.gravity = Gravity.START;
        drawer.setLayoutParams(dlp);
        drawer.setVisibility(View.GONE);
        root.addView(drawer);

        showPage(0, false);
        return root;
    }

    private LinearLayout buildDrawer() {
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setBackgroundColor(CARD);
        panel.setPadding(dp(12), dp(18), dp(12), dp(14));
        panel.setElevation(dp(8));

        TextView title = new TextView(this);
        title.setText("桌宠待办");
        title.setTextSize(15);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(TEXT);
        title.setPadding(dp(8), 0, dp(8), dp(16));
        panel.addView(title, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        drawerWrite = drawerItem("写计划", "记一条新事");
        drawerView = drawerItem("看计划", "全部待办 · 勾选完成");
        panel.addView(drawerWrite, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(58)));
        LinearLayout.LayoutParams gap = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(58));
        gap.topMargin = dp(6);
        panel.addView(drawerView, gap);

        drawerWrite.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                showPage(0, true);
                closeDrawer();
            }
        });
        drawerView.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                showPage(1, true);
                closeDrawer();
            }
        });

        View filler = new View(this);
        panel.addView(filler, new LinearLayout.LayoutParams(
                0, 0, 1f));

        TextView hint = new TextView(this);
        hint.setText("同步地址已预填\n可在「设置」里修改");
        hint.setTextSize(10);
        hint.setTextColor(MUTED);
        hint.setPadding(dp(8), dp(10), dp(8), 0);
        panel.addView(hint, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return panel;
    }

    private LinearLayout drawerItem(String label, String subtitle) {
        LinearLayout item = new LinearLayout(this);
        item.setOrientation(LinearLayout.VERTICAL);
        item.setGravity(Gravity.CENTER_VERTICAL);
        item.setPadding(dp(12), 0, dp(12), 0);

        TextView title = new TextView(this);
        title.setText(label);
        title.setTextSize(15);
        title.setTextColor(TEXT);
        item.addView(title, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView sub = new TextView(this);
        sub.setText(subtitle);
        sub.setTextSize(10);
        sub.setTextColor(SUB);
        sub.setPadding(0, dp(2), 0, 0);
        item.addView(sub, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        item.setTag(new TextView[]{title, sub});
        return item;
    }

    private void openDrawer() {
        if (drawer == null || drawer.getVisibility() == View.VISIBLE) {
            closeDrawer();
            return;
        }
        drawer.setVisibility(View.VISIBLE);
        drawer.setTranslationX(-drawer.getWidth() > 0 ? -drawer.getWidth() : -dp(260));
        drawer.animate().translationX(0f).setDuration(180).start();
        scrim.setVisibility(View.VISIBLE);
        scrim.setAlpha(0f);
        scrim.animate().alpha(1f).setDuration(180).start();
    }

    private void closeDrawer() {
        if (drawer == null || drawer.getVisibility() != View.VISIBLE) return;
        drawer.animate().translationX(-drawer.getWidth()).setDuration(160)
                .withEndAction(new Runnable() {
                    @Override
                    public void run() {
                        drawer.setVisibility(View.GONE);
                    }
                }).start();
        scrim.animate().alpha(0f).setDuration(160)
                .withEndAction(new Runnable() {
                    @Override
                    public void run() {
                        scrim.setVisibility(View.GONE);
                    }
                }).start();
    }

    /** The three lines, drawn rather than typed so no font can turn them into boxes. */
    private class Hamburger extends View {
        private final android.graphics.Paint paint =
                new android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG);

        Hamburger(android.content.Context context) {
            super(context);
            paint.setColor(TEXT);
            paint.setStrokeWidth(dp(2));
            paint.setStrokeCap(android.graphics.Paint.Cap.ROUND);
        }

        @Override
        protected void onDraw(android.graphics.Canvas canvas) {
            float left = dp(7);
            float right = getWidth() - dp(7);
            float middle = getHeight() / 2f;
            canvas.drawLine(left, middle - dp(6), right, middle - dp(6), paint);
            canvas.drawLine(left, middle, right, middle, paint);
            canvas.drawLine(left, middle + dp(6), right, middle + dp(6), paint);
        }
    }

    private View buildHeader() {
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(0, dp(12), 0, 0);

        View menu = new Hamburger(this);
        menu.setContentDescription("打开菜单");
        header.addView(menu, new LinearLayout.LayoutParams(dp(34), dp(34)));
        menu.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                openDrawer();
            }
        });

        TextView head = new TextView(this);
        head.setPadding(dp(8), 0, 0, 0);
        head.setText("桌宠待办");
        head.setTextSize(19);
        head.setTypeface(Typeface.DEFAULT_BOLD);
        head.setTextColor(TEXT);
        header.addView(head, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        counter = new TextView(this);
        counter.setTextSize(11);
        counter.setTextColor(SUB);
        counter.setPadding(0, 0, dp(8), 0);
        header.addView(counter);

        Button syncButton = new Button(this);
        syncButton.setText("同步");
        syncButton.setTextSize(11);
        styleChip(syncButton);
        header.addView(syncButton, new LinearLayout.LayoutParams(dp(48), dp(30)));
        syncButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                sync(true);
            }
        });

        Button settingsButton = new Button(this);
        settingsButton.setText("设置");
        settingsButton.setTextSize(11);
        settingsButton.setContentDescription("同步设置");
        styleChip(settingsButton);
        LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(dp(48), dp(30));
        slp.leftMargin = dp(6);
        header.addView(settingsButton, slp);
        settingsButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                openSettings();
            }
        });
        return header;
    }

    private View buildComposePane() {
        LinearLayout pane = new LinearLayout(this);
        pane.setOrientation(LinearLayout.VERTICAL);

        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(10), dp(10), dp(10), dp(10));
        card.setBackground(round(CARD, BORDER, 14));

        LinearLayout row1 = new LinearLayout(this);
        row1.setOrientation(LinearLayout.HORIZONTAL);
        row1.setGravity(Gravity.CENTER_VERTICAL);

        input = new EditText(this);
        input.setHint("记一件事…");
        input.setTextSize(15);
        input.setTextColor(TEXT);
        input.setHintTextColor(MUTED);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_TEXT);
        input.setBackground(null);
        input.setPadding(dp(6), 0, dp(6), 0);
        input.setMinHeight(dp(40));
        row1.addView(input, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        micButton = new Button(this);
        micButton.setText("语音");
        micButton.setTextSize(11);
        micButton.setContentDescription("语音输入");
        styleChip(micButton);
        LinearLayout.LayoutParams mlp = new LinearLayout.LayoutParams(dp(54), dp(40));
        mlp.leftMargin = dp(6);
        row1.addView(micButton, mlp);
        micButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                speak();
            }
        });

        addButton = new Button(this);
        addButton.setText("＋");
        addButton.setTextSize(18);
        addButton.setContentDescription("添加任务");
        stylePrimary(addButton);
        LinearLayout.LayoutParams alp = new LinearLayout.LayoutParams(dp(46), dp(40));
        alp.leftMargin = dp(6);
        row1.addView(addButton, alp);
        addButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                addOrSave();
            }
        });

        card.addView(row1, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        // Five levels, all visible at once: tap the one you want.
        LinearLayout prioRow = new LinearLayout(this);
        prioRow.setOrientation(LinearLayout.HORIZONTAL);
        prioRow.setGravity(Gravity.CENTER_VERTICAL);
        prioRow.setPadding(0, dp(10), 0, 0);
        for (int level = 1; level <= 5; level++) {
            final int chosen = level;
            TextView chip = new TextView(this);
            chip.setText(level + " " + prioName(level));
            chip.setTextSize(10);
            chip.setGravity(Gravity.CENTER);
            chip.setPadding(0, dp(7), 0, dp(7));
            chip.setContentDescription(prioName(level));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(32), 1f);
            if (level > 1) lp.leftMargin = dp(5);
            prioRow.addView(chip, lp);
            chip.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    prio = chosen;
                    updatePrioChips();
                }
            });
            prioChips[level - 1] = chip;
        }
        card.addView(prioRow, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout row3 = new LinearLayout(this);
        row3.setOrientation(LinearLayout.HORIZONTAL);
        row3.setGravity(Gravity.CENTER_VERTICAL);
        row3.setPadding(0, dp(8), 0, 0);

        timeButton = new Button(this);
        styleChip(timeButton);
        timeButton.setSingleLine(true);
        timeButton.setEllipsize(TextUtils.TruncateAt.END);
        row3.addView(timeButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, dp(32)));
        timeButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                pickDue();
            }
        });
        timeButton.setOnLongClickListener(new View.OnLongClickListener() {
            @Override
            public boolean onLongClick(View v) {
                dueAt = 0L;
                updateTimeButton();
                toast("已设为无截止时间");
                return true;
            }
        });

        View spacer = new View(this);
        row3.addView(spacer, new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        cancelButton = new Button(this);
        cancelButton.setText("取消编辑");
        styleChip(cancelButton);
        LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(dp(76), dp(32));
        clp.leftMargin = dp(6);
        row3.addView(cancelButton, clp);
        cancelButton.setVisibility(View.GONE);
        cancelButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                resetEditor();
            }
        });

        card.addView(row3, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        pane.addView(card, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView hint = new TextView(this);
        hint.setText("写完点 ＋ 保存；带截止时间的会在到期前 30 分钟和 2 分钟各提醒一次。");
        hint.setTextSize(11);
        hint.setTextColor(SUB);
        hint.setPadding(dp(4), dp(10), dp(4), 0);
        pane.addView(hint, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        updatePrioChips();
        updateTimeButton();
        return pane;
    }

    private View buildListPane() {
        LinearLayout pane = new LinearLayout(this);
        pane.setOrientation(LinearLayout.VERTICAL);

        section = new TextView(this);
        section.setTextSize(11);
        section.setTextColor(SUB);
        section.setPadding(dp(4), 0, dp(4), dp(8));
        pane.addView(section, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        FrameLayout wrap = new FrameLayout(this);
        pane.addView(wrap, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        listView = new ListView(this);
        listView.setDivider(null);
        listView.setDividerHeight(0);
        listView.setCacheColorHint(Color.TRANSPARENT);
        listView.setSelector(new android.graphics.drawable.ColorDrawable(Color.TRANSPARENT));
        adapter = new TaskAdapter();
        listView.setAdapter(adapter);
        wrap.addView(listView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        emptyView = new TextView(this);
        emptyView.setTextSize(13);
        emptyView.setTextColor(SUB);
        emptyView.setGravity(Gravity.CENTER);
        emptyView.setPadding(dp(12), dp(40), dp(12), dp(12));
        emptyView.setVisibility(View.GONE);
        wrap.addView(emptyView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP));
        return pane;
    }

    private void showPage(int index, boolean animate) {
        page = index;
        if (composePane == null || listPane == null) return;
        composePane.setVisibility(index == 0 ? View.VISIBLE : View.GONE);
        listPane.setVisibility(index == 1 ? View.VISIBLE : View.GONE);
        paintDrawerItem(drawerWrite, index == 0);
        paintDrawerItem(drawerView, index == 1);
        if (index == 1) refresh();
    }

    private void paintDrawerItem(LinearLayout item, boolean selected) {
        if (item == null) return;
        item.setBackground(selected ? round(CHIP, 0, 10) : null);
        TextView[] texts = (TextView[]) item.getTag();
        if (texts != null && texts.length > 0) {
            texts[0].setTextColor(TEXT);
            texts[0].setTypeface(selected ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        }
    }

    // ----------------------------------------------------------------- list

    private List<Task> sortedPending() {
        List<Task> tasks = store.pending();
        Collections.sort(tasks, new Comparator<Task>() {
            @Override
            public int compare(Task a, Task b) {
                if (a.prio != b.prio) return a.prio - b.prio;      // 1 最重要先来
                long ad = a.dueAt == 0 ? Long.MAX_VALUE : a.dueAt;
                long bd = b.dueAt == 0 ? Long.MAX_VALUE : b.dueAt;
                if (ad != bd) return ad < bd ? -1 : 1;
                return Long.compare(b.updatedAt, a.updatedAt);
            }
        });
        return tasks;
    }

    private void refresh() {
        lastSig = signature();
        int total = store.all().size();
        List<Task> pending = sortedPending();
        int done = 0;
        for (Task task : store.all()) if (task.done) done++;

        if (adapter != null) adapter.setItems(pending);
        if (section != null) {
            section.setText("未完成 " + pending.size() + " 条");
        }
        if (emptyView != null) {
            boolean connected = store.lastSync() != null && !store.lastSync().isEmpty();
            emptyView.setText(connected
                    ? "电脑连上了，但本地一条都没有\n点右上角「同步」再拉一次"
                    : "还没有待办\n在「写计划」里记一条");
            emptyView.setVisibility(pending.isEmpty() ? View.VISIBLE : View.GONE);
        }
        updateCounter();
        updateStatus();
    }

    private String signature() {
        StringBuilder sb = new StringBuilder();
        for (Task t : store.all()) {
            sb.append(t.id).append(':').append(t.updatedAt).append(':')
                    .append(t.done ? 1 : 0).append(';');
        }
        return sb.toString();
    }

    private void refreshIfChanged() {
        if (!signature().equals(lastSig)) refresh();
    }

    private class TaskAdapter extends BaseAdapter {
        private final List<Task> items = new ArrayList<>();

        void setItems(List<Task> tasks) {
            items.clear();
            items.addAll(tasks);
            notifyDataSetChanged();
        }

        @Override
        public int getCount() {
            return items.size();
        }

        @Override
        public Object getItem(int position) {
            return items.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            final Task task = items.get(position);
            LinearLayout row = new LinearLayout(MainActivity.this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);
            row.setPadding(dp(10), dp(10), dp(12), dp(10));
            row.setBackground(round(CARD, BORDER, 12));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lp.bottomMargin = dp(8);
            row.setLayoutParams(lp);
            applyRipple(row);

            CheckBox box = new CheckBox(MainActivity.this);
            box.setButtonTintList(android.content.res.ColorStateList.valueOf(
                    prioColor(task.prio)));
            row.addView(box, new LinearLayout.LayoutParams(dp(34), dp(34)));
            box.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    completeTask(task);
                }
            });

            View strip = new View(MainActivity.this);
            strip.setBackground(round(prioColor(task.prio), 0, 2));
            LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(dp(3), dp(30));
            slp.leftMargin = dp(2);
            slp.rightMargin = dp(10);
            row.addView(strip, slp);

            LinearLayout col = new LinearLayout(MainActivity.this);
            col.setOrientation(LinearLayout.VERTICAL);
            row.addView(col, new LinearLayout.LayoutParams(
                    0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

            TextView title = new TextView(MainActivity.this);
            title.setText(task.title);
            title.setTextSize(15);
            title.setTextColor(TEXT);
            title.setMaxLines(2);
            title.setEllipsize(TextUtils.TruncateAt.END);
            col.addView(title, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

            TextView meta = new TextView(MainActivity.this);
            meta.setText(dueLine(task));
            meta.setTextSize(11);
            meta.setTextColor(dueColor(task));
            meta.setSingleLine(true);
            meta.setEllipsize(TextUtils.TruncateAt.END);
            meta.setPadding(0, dp(3), 0, 0);
            col.addView(meta, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

            TextView badge = new TextView(MainActivity.this);
            badge.setText(prioName(task.prio));
            badge.setTextSize(10);
            badge.setTextColor(Color.WHITE);
            badge.setGravity(Gravity.CENTER);
            badge.setBackground(round(prioColor(task.prio), 0, 10));
            badge.setPadding(dp(7), dp(3), dp(7), dp(3));
            LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            blp.leftMargin = dp(8);
            row.addView(badge, blp);

            row.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    openActions(task);
                }
            });
            return row;
        }
    }

    /** Tick the box, the task is done everywhere. Same as the PC: no undo. */
    private void completeTask(Task task) {
        store.finish(task.id);
        refresh();
        Notify.updateOngoing(this);
        sync(false);
        toast("已完成");
    }

    private void openActions(final Task task) {
        new AlertDialog.Builder(this)
                .setTitle(shortTitle(task.title))
                .setItems(new String[]{"完成", "编辑", "删除"}, new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        if (which == 0) {
                            completeTask(task);
                        } else if (which == 1) {
                            beginEdit(task);
                        } else {
                            store.remove(task.id);
                            refresh();
                            Notify.updateOngoing(MainActivity.this);
                            sync(false);
                        }
                    }
                })
                .show();
    }

    // ---------------------------------------------------------------- compose

    private void beginEdit(Task task) {
        editingId = task.id;
        input.setText(task.title);
        input.setSelection(input.getText().length());
        prio = Task.clampPrio(task.prio);
        dueAt = task.dueAt;
        addButton.setText("保存");
        cancelButton.setVisibility(View.VISIBLE);
        updatePrioChips();
        updateTimeButton();
        showPage(0, true);
        input.requestFocus();
    }

    private void resetEditor() {
        editingId = null;
        input.setText("");
        prio = 3;
        dueAt = 0L;
        addButton.setText("＋");
        cancelButton.setVisibility(View.GONE);
        updatePrioChips();
        updateTimeButton();
    }

    private void addOrSave() {
        String text = input.getText().toString().trim();
        if (text.isEmpty()) {
            toast("先写点什么");
            return;
        }
        if (editingId != null) {
            Task task = store.find(editingId);
            if (task != null) {
                task.title = text;
                task.prio = prio;
                task.dueAt = dueAt;
                store.upsert(task);
            }
            resetEditor();
        } else {
            store.upsert(Task.create(text, dueAt, prio));
            input.setText("");
            dueAt = 0L;
            updateTimeButton();
        }
        Alarms.rescheduleAll(this);
        refresh();
        Notify.updateOngoing(this);
        sync(false);
        // Stay on 写计划: adding another item should not cost a navigation.
    }

    private void updatePrioChips() {
        for (int level = 1; level <= 5; level++) {
            TextView chip = prioChips[level - 1];
            if (chip == null) continue;
            boolean on = level == prio;
            chip.setBackground(round(on ? prioColor(level) : CHIP, 0, 10));
            chip.setTextColor(on ? Color.WHITE : TEXT);
            chip.setTypeface(on ? Typeface.DEFAULT_BOLD : Typeface.DEFAULT);
        }
    }

    private void updateTimeButton() {
        if (timeButton == null) return;
        if (dueAt <= 0) {
            timeButton.setText("无截止时间");
        } else {
            timeButton.setText(new SimpleDateFormat("MM-dd HH:mm", Locale.CHINA)
                    .format(new Date(dueAt)));
        }
    }

    private void pickDue() {
        Calendar base = Calendar.getInstance();
        if (dueAt > 0) base.setTimeInMillis(dueAt);
        final Calendar picked = Calendar.getInstance();
        new DatePickerDialog(this, new DatePickerDialog.OnDateSetListener() {
            @Override
            public void onDateSet(DatePicker view, int year, int month, int day) {
                picked.set(year, month, day, base.get(Calendar.HOUR_OF_DAY),
                        base.get(Calendar.MINUTE), 0);
                picked.set(Calendar.MILLISECOND, 0);
                new TimePickerDialog(MainActivity.this, new TimePickerDialog.OnTimeSetListener() {
                    @Override
                    public void onTimeSet(TimePicker view, int hour, int minute) {
                        picked.set(Calendar.HOUR_OF_DAY, hour);
                        picked.set(Calendar.MINUTE, minute);
                        dueAt = picked.getTimeInMillis();
                        updateTimeButton();
                    }
                }, base.get(Calendar.HOUR_OF_DAY), base.get(Calendar.MINUTE), true).show();
            }
        }, base.get(Calendar.YEAR), base.get(Calendar.MONTH),
                base.get(Calendar.DAY_OF_MONTH)).show();
    }

    // ------------------------------------------------------------------ voice

    /** Tap to start listening, tap again to stop. Uses the in-app recognizer. */
    private void speak() {
        if (listening) {
            stopListening();
            return;
        }
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            // No on-device recogniser: fall back to whatever app handles the intent.
            Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                    RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "zh-CN");
            try {
                startActivityForResult(intent, REQ_SPEECH);
                return;
            } catch (Exception ignored) {
                toast("这台手机没有语音识别服务：装「讯飞语记」等语音引擎，"
                        + "或用输入法键盘上的麦克风");
                return;
            }
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            pendingVoice = true;
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_MIC);
            return;
        }
        startListening();
    }

    private void startListening() {
        if (recognizer == null) {
            recognizer = SpeechRecognizer.createSpeechRecognizer(this);
            recognizer.setRecognitionListener(new RecognitionListener() {
                @Override
                public void onReadyForSpeech(Bundle params) {
                    toast("开始说话，说完再点一次「语音」");
                }

                @Override
                public void onBeginningOfSpeech() {
                }

                @Override
                public void onRmsChanged(float rmsdB) {
                }

                @Override
                public void onBufferReceived(byte[] buffer) {
                }

                @Override
                public void onEndOfSpeech() {
                }

                @Override
                public void onError(int error) {
                    listening = false;
                    if (micButton != null) micButton.setText("语音");
                    String reason;
                    switch (error) {
                        case SpeechRecognizer.ERROR_NO_MATCH:
                            reason = "没听清，再说一次";
                            break;
                        case SpeechRecognizer.ERROR_SPEECH_TIMEOUT:
                            reason = "没听到声音";
                            break;
                        case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS:
                            reason = "没有麦克风权限";
                            break;
                        default:
                            reason = "识别失败（" + error + "）";
                            break;
                    }
                    toast(reason);
                }

                @Override
                public void onResults(Bundle results) {
                    listening = false;
                    if (micButton != null) micButton.setText("语音");
                    ArrayList<String> texts = results == null ? null
                            : results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
                    if (texts != null && !texts.isEmpty()) {
                        input.setText(texts.get(0));
                        input.setSelection(input.getText().length());
                    }
                }

                @Override
                public void onPartialResults(Bundle partialResults) {
                    ArrayList<String> texts = partialResults == null ? null
                            : partialResults.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
                    if (texts != null && !texts.isEmpty()) {
                        input.setText(texts.get(0));
                        input.setSelection(input.getText().length());
                    }
                }

                @Override
                public void onEvent(int eventType, Bundle params) {
                }
            });
        }
        try {
            Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                    RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "zh-CN");
            intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
            intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3);
            recognizer.startListening(intent);
            listening = true;
            if (micButton != null) micButton.setText("听着…");
        } catch (Exception error) {
            listening = false;
            if (micButton != null) micButton.setText("语音");
            toast("麦克风启动失败：" + error.getClass().getSimpleName());
        }
    }

    private void stopListening() {
        if (recognizer != null) {
            try {
                recognizer.stopListening();
            } catch (Exception ignored) {
                // already stopped
            }
        }
        listening = false;
        if (micButton != null) micButton.setText("语音");
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_MIC) {
            boolean granted = grantResults.length > 0
                    && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            if (granted && pendingVoice) {
                pendingVoice = false;
                startListening();
            } else if (!granted) {
                pendingVoice = false;
                toast("没有麦克风权限，语音用不了；也可以点输入框用键盘上的麦克风");
            }
        }
    }

    @Override
    protected void onDestroy() {
        if (recognizer != null) {
            try {
                recognizer.destroy();
            } catch (Exception ignored) {
                // nothing to release
            }
            recognizer = null;
        }
        super.onDestroy();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_SPEECH && resultCode == RESULT_OK && data != null) {
            ArrayList<String> results =
                    data.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS);
            if (results != null && !results.isEmpty()) {
                input.setText(results.get(0));
                input.setSelection(input.getText().length());
            }
        }
    }

    // ------------------------------------------------------------------- sync

    private void sync(final boolean loud) {
        Sync.background(this, new Sync.Callback() {
            @Override
            public void done(boolean ok, String message) {
                if (ok) {
                    Alarms.rescheduleAll(MainActivity.this);
                    refreshIfChanged();
                    updateStatus();
                    Notify.updateOngoing(MainActivity.this);
                    if (loud) toast(message);
                } else {
                    updateStatus();
                    if (loud) toast("同步失败：" + message);
                }
            }
        });
    }

    private void updateStatus() {
        if (status == null) return;
        String url = store.serverUrl();
        String last = store.lastSync();
        int pending = store.pending().size();
        if (url == null || url.trim().isEmpty()) {
            status.setText("还没设置同步地址 · 点右上角「设置」");
        } else if (last == null || last.isEmpty()) {
            status.setText("还没连上过电脑 · 检查 WiFi / Tailscale 和地址");
        } else {
            status.setText("上次同步 " + last + " · " + pending + " 条未完成");
        }
    }

    private void updateCounter() {
        if (counter != null) counter.setText(store.pending().size() + " 条");
    }

    private void openSettings() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(16), dp(8), dp(16), 0);

        TextView hint = new TextView(this);
        hint.setText("照着电脑上的「手机同步」填，端口不写默认 8765。"
                + "主地址填局域网那个（在家最快）；想让手机在任何网络都能同步，"
                + "就把 Tailscale 那个地址填进备用地址。");
        hint.setTextSize(12);
        hint.setTextColor(SUB);
        box.addView(hint);

        final EditText serverBox = new EditText(this);
        serverBox.setHint("192.168.1.5:8765");
        serverBox.setText(store.serverUrl());
        serverBox.setTextSize(14);
        serverBox.setInputType(InputType.TYPE_CLASS_TEXT);
        box.addView(serverBox);

        final EditText fallbackBox = new EditText(this);
        fallbackBox.setHint("备用地址（可选）：100.x.y.z:8765");
        fallbackBox.setText(store.fallbackUrl());
        fallbackBox.setTextSize(14);
        fallbackBox.setInputType(InputType.TYPE_CLASS_TEXT);
        box.addView(fallbackBox);

        final EditText tokenBox = new EditText(this);
        tokenBox.setHint("同步令牌");
        tokenBox.setText(store.token());
        tokenBox.setTextSize(14);
        tokenBox.setInputType(InputType.TYPE_CLASS_TEXT);
        box.addView(tokenBox);

        new AlertDialog.Builder(this)
                .setTitle("同步设置")
                .setView(box)
                .setPositiveButton("保存", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        store.setServerUrl(serverBox.getText().toString().trim());
                        store.setFallbackUrl(fallbackBox.getText().toString().trim());
                        store.setToken(tokenBox.getText().toString().trim());
                        updateStatus();
                        sync(true);
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    // -------------------------------------------------------------- formatting

    private static String prioName(int p) {
        int index = Math.max(1, Math.min(5, p)) - 1;
        return PRIO_NAMES[index];
    }

    private static int prioColor(int p) {
        int index = Math.max(1, Math.min(5, p)) - 1;
        return PRIO_COLORS[index];
    }

    private int dueColor(Task task) {
        if (task.dueAt <= 0) return SUB;
        long left = task.dueAt - System.currentTimeMillis();
        if (left < 0) return OVERDUE;
        if (left <= UPCOMING_MS) return WARN;
        return SUB;
    }

    private String dueLine(Task task) {
        if (task.dueAt <= 0) return "无截止时间";
        String when = new SimpleDateFormat("MM-dd HH:mm", Locale.CHINA)
                .format(new Date(task.dueAt));
        long left = task.dueAt - System.currentTimeMillis();
        return left < 0 ? when + " · 已过期" : when + " · 还有 " + humanize(left);
    }

    private String humanize(long ms) {
        if (ms <= 0) return "0 分钟";
        long minutes = ms / 60000;
        if (minutes < 60) return Math.max(1, minutes) + " 分钟";
        long hours = minutes / 60;
        if (hours < 24) return hours + " 小时 " + (minutes % 60) + " 分";
        return (hours / 24) + " 天 " + (hours % 24) + " 小时";
    }

    private String shortTitle(String title) {
        return title.length() > 18 ? title.substring(0, 18) + "…" : title;
    }

    // ------------------------------------------------------------- permissions

    private boolean notificationsAllowed() {
        NotificationManager manager =
                (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= 33) {
            return checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    == PackageManager.PERMISSION_GRANTED;
        }
        return manager == null || manager.areNotificationsEnabled();
    }

    private boolean exactAlarmsAllowed() {
        if (Build.VERSION.SDK_INT < 31) return true;
        AlarmManager manager = (AlarmManager) getSystemService(ALARM_SERVICE);
        return manager != null && manager.canScheduleExactAlarms();
    }

    private boolean batteryUnrestricted() {
        PowerManager manager = (PowerManager) getSystemService(POWER_SERVICE);
        return manager == null || manager.isIgnoringBatteryOptimizations(getPackageName());
    }

    private void askForMissingPermissions() {
        if (notificationsAllowed() && exactAlarmsAllowed() && batteryUnrestricted()) return;
        String[] items = {
                (notificationsAllowed() ? "✓ 通知已允许" : "✗ 通知：不给就收不到提醒"),
                (exactAlarmsAllowed() ? "✓ 闹钟和提醒已允许" : "✗ 闹钟和提醒：不给会晚几分钟"),
                (batteryUnrestricted() ? "✓ 后台不受限制" : "✗ 电池优化：不给后台会被系统杀掉"),
        };
        new AlertDialog.Builder(this)
                .setTitle("还差几项，点一下去开")
                .setItems(items, new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        if (which == 0) openNotificationSettings();
                        else if (which == 1) openExactAlarmSettings();
                        else openBatterySettings();
                    }
                })
                .setPositiveButton("完成", null)
                .show();
    }

    private void openNotificationSettings() {
        try {
            Intent intent = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS);
            intent.putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
            startActivity(intent);
        } catch (Exception ignored) {
            openAppDetails();
        }
    }

    private void openExactAlarmSettings() {
        if (Build.VERSION.SDK_INT >= 31) {
            try {
                startActivity(new Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                        Uri.parse("package:" + getPackageName())));
                return;
            } catch (Exception ignored) {
                // fall through
            }
        }
        openAppDetails();
    }

    private void openBatterySettings() {
        try {
            startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName())));
        } catch (Exception ignored) {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception ignoredToo) {
                openAppDetails();
            }
        }
    }

    private void openAppDetails() {
        try {
            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:" + getPackageName())));
        } catch (Exception ignored) {
            toast("请到系统设置里手动找到「桌宠待办」");
        }
    }

    private void askNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},
                        REQ_NOTIFY);
            }
        }
    }

    // -------------------------------------------------------------- safety nets

    private void applyInsets(final View root) {
        final int side = dp(8), top = dp(12), bottom = dp(8);
        root.setPadding(side, top, side, bottom);
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View view, WindowInsets insets) {
                int insetTop = 0, insetBottom = 0, insetLeft = 0, insetRight = 0;
                if (Build.VERSION.SDK_INT >= 30) {
                    android.graphics.Insets bars = insets.getInsets(
                            WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                    insetTop = bars.top;
                    insetBottom = bars.bottom;
                    insetLeft = bars.left;
                    insetRight = bars.right;
                } else if (Build.VERSION.SDK_INT >= 20) {
                    insetTop = insets.getSystemWindowInsetTop();
                    insetBottom = insets.getSystemWindowInsetBottom();
                    insetLeft = insets.getSystemWindowInsetLeft();
                    insetRight = insets.getSystemWindowInsetRight();
                }
                view.setPadding(side + insetLeft, top + insetTop,
                        side + insetRight, bottom + insetBottom);
                return insets;
            }
        });
        root.requestApplyInsets();
    }

    private View buildFallback(Throwable failure) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackgroundColor(BG);
        box.setPadding(dp(20), dp(28), dp(20), dp(20));

        TextView title = new TextView(this);
        title.setText("界面没能正常加载");
        title.setTextSize(19);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(TEXT);
        box.addView(title);

        TextView detail = new TextView(this);
        java.io.StringWriter writer = new java.io.StringWriter();
        failure.printStackTrace(new java.io.PrintWriter(writer));
        String trace = writer.toString();
        detail.setText(trace.length() > 700 ? trace.substring(0, 700) : trace);
        detail.setTextSize(10);
        detail.setTextColor(SUB);
        detail.setPadding(0, dp(10), 0, dp(16));
        box.addView(detail);

        Button settings = new Button(this);
        settings.setText("打开同步设置");
        stylePrimary(settings);
        settings.setLayoutParams(new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(46)));
        settings.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                openSettings();
            }
        });
        box.addView(settings);

        Button syncButton = new Button(this);
        syncButton.setText("立即同步");
        styleChip(syncButton);
        LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(44));
        slp.topMargin = dp(10);
        syncButton.setLayoutParams(slp);
        syncButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                sync(true);
            }
        });
        box.addView(syncButton);
        return box;
    }

    // ------------------------------------------------------------------ helpers

    private void styleChip(Button b) {
        b.setAllCaps(false);
        b.setTextSize(12);
        b.setTextColor(TEXT);
        b.setBackground(round(CHIP, 0, 12));
        b.setPadding(dp(10), 0, dp(10), 0);
        b.setMinHeight(0);
        b.setMinWidth(0);
        b.setStateListAnimator(null);
    }

    private void stylePrimary(Button b) {
        b.setAllCaps(false);
        b.setTextColor(0xFF10243F);
        b.setBackground(round(ACCENT, ACCENT_DARK, 12));
        b.setPadding(dp(12), 0, dp(12), 0);
        b.setMinHeight(0);
        b.setMinWidth(0);
        b.setStateListAnimator(null);
    }

    private void applyRipple(View view) {
        try {
            TypedValue value = new TypedValue();
            if (getTheme().resolveAttribute(android.R.attr.selectableItemBackground,
                    value, true)) {
                view.setForeground(getDrawable(value.resourceId));
            }
        } catch (Exception ignored) {
            // purely decorative
        }
    }

    private GradientDrawable round(int fill, int stroke, int radiusDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(fill);
        d.setCornerRadius(dp(radiusDp));
        if (stroke != 0) d.setStroke(dp(1), stroke);
        return d;
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density + 0.5f);
    }

    private void toast(String text) {
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show();
    }
}
