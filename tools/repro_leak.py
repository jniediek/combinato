#!/usr/bin/env python3
"""
Headless reproduction of the css-gui redraw slowdown (Changes.md #2).

Opens consecutive channels of a job list in a hidden SpikeSorter window,
clicks through groups and clusters like a user would, and prints per
channel: redraw ("Update time") durations, how many redraws one click
triggers, artist counts in the group overview figure, Qt widget count
and process memory.

READ-ONLY:
- every HDF5 file is opened in mode 'r' (writes would raise an error)
- saving is disabled (Sessions.save and the save action raise an error)
- combinato's logs/ folder is written to a fresh temporary folder

Usage:
    conda activate combinato_p39
    python tools/repro_leak.py /path/to/session_folder \
        --jobs do_manual_pos.txt --label sort_pos_seb --n 12
"""
from __future__ import print_function, division
import argparse
import os
import sys
import tempfile
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    parser.add_argument('basedir', help='session folder with the job list')
    parser.add_argument('--jobs', default='do_manual_pos.txt',
                        help='job list file inside basedir')
    parser.add_argument('--label', default='sort_pos_seb',
                        help='sorting label (folder name inside each channel)')
    parser.add_argument('--start', type=int, default=0,
                        help='index of the first job to open')
    parser.add_argument('--n', type=int, default=12,
                        help='number of consecutive jobs to open')
    parser.add_argument('--groups', type=int, default=4,
                        help='groups to click through per channel')
    parser.add_argument('--no-compare', action='store_true',
                        help='skip the group comparison step')
    parser.add_argument('--verbose', action='store_true',
                        help='keep combinato console logging')
    return parser.parse_args()


def make_read_only():
    """force all PyTables opens to read-only mode"""
    import tables
    original_open = tables.open_file

    def read_only_open(filename, mode='r', *args, **kwargs):
        return original_open(filename, 'r', *args, **kwargs)

    tables.open_file = read_only_open


def block_saving():
    from combinato.guisort.sessions import Sessions
    from combinato.guisort.sorter import SpikeSorter

    def refuse(*args, **kwargs):
        raise RuntimeError('repro_leak.py is read-only: saving is disabled')

    Sessions.save = refuse
    Sessions.export_to_matfile = refuse
    SpikeSorter.actionSave_triggered = refuse
    SpikeSorter.action_export_triggered = refuse


def overview_counts(stats):
    """total images and children over all axes of the overview figure"""
    axes = stats['figures'].get('GroupOverviewFigure', [])
    return (sum(ax['images'] for ax in axes),
            sum(ax['lines'] for ax in axes),
            sum(ax['children'] for ax in axes))


def main():
    args = parse_args()
    basedir = os.path.abspath(args.basedir)
    with open(os.path.join(basedir, args.jobs)) as fid:
        jobs = [line.strip() for line in fid if line.strip()]
    jobs = jobs[args.start:args.start + args.n]

    # combinato writes logs/ into the working directory on import
    workdir = tempfile.mkdtemp(prefix='combinato_repro_')
    os.chdir(workdir)
    sys.path.insert(0, REPO)
    make_read_only()

    import logging
    import numpy as np
    from PyQt5.QtWidgets import QApplication
    import combinato  # noqa: F401  (configures logging)
    from combinato.guisort.sorter import SpikeSorter
    from combinato.guisort.sort_widgets import leak_stats
    block_saving()

    if not args.verbose:
        for handler in logging.getLogger('combinato').handlers:
            if type(handler) is logging.StreamHandler:
                handler.setLevel(logging.WARNING)

    print('combinato logs: {}'.format(os.path.join(workdir, 'logs')))
    print('jobs: {} .. {} ({}), label {}'.format(
        jobs[0], jobs[-1], len(jobs), args.label))

    app = QApplication(sys.argv[:1])
    win = SpikeSorter(parent=None, arg=['repro'])
    win.resize(1600, 1000)
    win.show()
    app.processEvents()

    # same state the job-list dialog sets up
    win.basedir = basedir
    win.job_names = jobs
    win.job_label = args.label
    win.job_start_time_ms = 0
    win.job_stop_time_ms = np.inf
    win.tabWidget.setCurrentWidget(win.oneGroupTab)

    # time every overview redraw
    overview = win.groupOverviewFigure
    update_ms = []
    original_update = overview.updateInfo

    def timed_update(group):
        t1 = time.perf_counter()
        original_update(group)
        update_ms.append((time.perf_counter() - t1) * 1000)

    overview.updateInfo = timed_update

    header = ('{:>3} {:<8} {:>6} {:>7} {:>8} {:>8} {:>8} {:>6} {:>6} '
              '{:>7} {:>7} {:>8} {:>7}')
    print(header.format('#', 'channel', 'groups', 'spikes', 'open_ms',
                        'click_ms', 'max_ms', 'upd/c', 'mark/c',
                        'images', 'lines', 'children', 'widgets'),
          ' rss_MB')

    for job_index, job in enumerate(jobs):
        channel = os.path.basename(os.path.dirname(job))
        if win.backend is not None and win.backend.sessions is not None:
            win.backend.sessions.dirty = False  # never show the save dialog

        del update_ms[:]
        try:
            win.open_job(job_index)
        except Exception as error:  # e.g. missing sorting folder
            print('{:>3} {:<8} could not open: {}'.format(
                job_index, channel, error))
            continue
        app.processEvents()
        open_ms = sum(update_ms)

        session = win.backend.sessions
        n_spikes = sum(len(c.times) for g in session.groupsById.values()
                       for c in g.clusters)

        # click through groups and select the first cluster in each
        del update_ms[:]
        upd_per_click = []
        mark_per_click = []
        n_groups = win.groupComboBox.count()
        for combo_index in range(1, min(n_groups, args.groups + 1)):
            before = leak_stats()['counters']
            win.groupComboBox.setCurrentIndex(combo_index)
            app.processEvents()
            middle = leak_stats()['counters']
            upd_per_click.append(middle['updateInfo'] - before['updateInfo'])

            model = win.listView.model()
            if model is not None and model.rowCount() > 0:
                win.listView.setCurrentIndex(model.index(0))
                app.processEvents()
                after = leak_stats()['counters']
                mark_per_click.append(after['mark'] - middle['mark'])

        click_ms = list(update_ms)

        # compare the first two non-empty groups (known crash is caught,
        # it is not part of this change)
        if not args.no_compare:
            names = [g.name for g in session.groupsById.values()
                     if len(g.clusters)]
            if len(names) >= 2:
                win.tabWidget.setCurrentWidget(win.compareTab)
                app.processEvents()
                win.groupOnecomboBox.setCurrentText(names[0])
                win.groupTwoComboBox.setCurrentText(names[1])
                try:
                    win.compare_groups()
                except ValueError:
                    pass
                win.tabWidget.setCurrentWidget(win.oneGroupTab)
                app.processEvents()

        stats = leak_stats()
        images, lines, children = overview_counts(stats)
        print(header.format(
            job_index, channel, n_groups, n_spikes,
            '{:.0f}'.format(open_ms),
            '{:.0f}'.format(np.mean(click_ms)) if click_ms else '-',
            '{:.0f}'.format(max(click_ms)) if click_ms else '-',
            '{:.1f}'.format(np.mean(upd_per_click)) if upd_per_click else '-',
            '{:.1f}'.format(np.mean(mark_per_click)) if mark_per_click else '-',
            images, lines, children, stats['widgets']),
            ' {:.0f}'.format(stats['rss_mb']))
        sys.stdout.flush()

    win.close()


if __name__ == '__main__':
    main()
