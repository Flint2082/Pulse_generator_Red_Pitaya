function build_pulse_generator(max_pulses, design)
%BUILD_PULSE_GENERATOR Regenerate the out_1..out_3 pulse subsystems.
%
%   build_pulse_generator(511)              pulse tables of 511 pulses per output
%   build_pulse_generator([511 511 63])     per output
%   build_pulse_generator(64, 'registers')  the older design: 64 start/stop register pairs per output
%
%   'table' (the default) stores each output's pulses in two shared BRAMs,
%   out_<k>_start and out_<k>_stop (the first and the last tick of each pulse,
%   sorted), and plays them through a ring of K registers and one comparator,
%   so the logic per output stays the same size for any number of pulses. Each
%   BRAM has 2^aw entries (aw = ceil(log2(max_pulses + 1))); the last one
%   always holds the end marker 0xFFFFFFFF, so a table holds 2^aw - 1 pulses.
%   The register out_<k>_last holds the index of the last pulse.
%
%   There are no timing rules: pulses may be 1 tick long and 1 tick apart and
%   may run up to the period end. The Python side writes the tables only while
%   the generator is stopped and then resets the counter, which also restarts
%   the tables. The logic works for any BRAM read latency of 1..LMAX clocks; it
%   is modelled cycle by cycle in tools/pulse_table_model.py (the class Output
%   is the same logic, signal by signal), so change both together.
%
%   Every output lags the counter by DL + 1 clocks, for any table size, so the
%   outputs stay in sync with each other.
%
%   Each output is a subsystem out_<k> with two inputs (counter, and rst: the
%   counter reset pulse) and one output (pulse signal). Only the inside of
%   these subsystems is rebuilt; at the top level the script adds, once, the
%   register pulse_table_info and a From 'rst' into every out_<k>.
%
%   CASPER names registers and BRAMs after their path, so out_<k>/start appears
%   in the .fpg file as out_<k>_start, the name the Python code uses.
%
%   First run only: the old layout (pulse_logic_<k> referenced subsystems with
%   the registers at the top level) is replaced by the out_<k> subsystems,
%   keeping the counter input and output connections.
%
%   Run with the CASPER toolflow on the MATLAB path (after startsg). Save or
%   close the model first. Afterwards, compile the bitstream as usual; the
%   Python side detects the design and the table size from the new .fpg file.

if nargin < 2
    design = 'table';
end
top = 'pulse_generator';
n_outputs = 3;

% Timing of the table logic. Keep in step with tools/pulse_table_model.py.
LMAX = 6;            % largest BRAM read latency (clocks) the logic allows
K = 8;               % ring registers per output (a power of 2; 6 is the least that works)
DL = 2 * LMAX + 7;   % the compare counter lags the counter by DL clocks (2*LMAX+3 is the least)
TABLE_FORMAT = 3;    % table layout version; the Python side checks it

if isscalar(max_pulses)
    max_pulses = repmat(max_pulses, 1, n_outputs);
end
assert(numel(max_pulses) == n_outputs, 'Give one pulse count, or one per output (%d values)', n_outputs);
assert(all(max_pulses >= 1 & max_pulses == round(max_pulses)), 'Pulse counts must be positive integers');

% Work in this folder so the model is found by name
prev_dir = cd(fileparts(mfilename('fullpath')));
restore_dir = onCleanup(@() cd(prev_dir));

if bdIsLoaded(top) && strcmp(get_param(top, 'Dirty'), 'on')
    error('%s has unsaved changes. Save or close it first.', top);
end
load_system(top);

for k = 1:n_outputs
    blk = sprintf('%s/out_%d', top, k);
    if getSimulinkBlockHandle(blk) == -1
        migrate_output(top, k);
    end
end

switch design
    case 'table'
        aw = max(1, ceil(log2(max_pulses + 1)));
        assert(all(aw <= 12), 'At most 4095 pulses per output (BRAM budget)');
        ensure_table_info(top, LMAX + 256*DL + 65536*K + 2^24*TABLE_FORMAT);
        for k = 1:n_outputs
            ensure_rst_input(top, k);
            build_table_output(sprintf('%s/out_%d', top, k), aw(k), LMAX, K, DL);
        end
        capacity = 2.^aw - 1;
        bram36 = sum(ceil(2.^aw * 32 / 16384));   % two BRAMs per output, in 18 Kb halves (512 x 32)
        fprintf(['Done: pulse tables of %s pulses on out_1..out_%d, about %g BRAM36 in total.\n' ...
                 'No timing rules; the outputs follow the counter %d clocks late.\n'], ...
                mat2str(capacity), n_outputs, bram36, DL + 1);
    case 'registers'
        for k = 1:n_outputs
            build_register_output(sprintf('%s/out_%d', top, k), max_pulses(k));
        end
        fprintf('Done: %s pulses on out_1..out_%d, %d pulse registers in total.\n', ...
                mat2str(max_pulses), n_outputs, 2*sum(max_pulses));
    otherwise
        error('Unknown design ''%s''; use ''table'' or ''registers''.', design);
end
save_system(top);
end


% =========================================================================
% Pulse table
% =========================================================================

function build_table_output(blk, aw, LMAX, K, DL)
% Fill out_<k> with the pulse table logic. Ports: in 1 = counter, in 2 = rst
% (the counter reset pulse), out 1 = pulse signal. Signals, one clock per step
% (the class Output in tools/pulse_table_model.py is the same logic):
%   cd        counter delayed by DL: the counter the output compares against
%   mv        cd changes on the next clock (the counter is running)
%   since     clocks since the last reset, saturating at DL
%   flushing  a reset in the last LMAX clocks: no reads, BRAM output dropped
%   sat       since == DL: cd has reached the last reset, the head may play
%   ra        reader address, back to 0 after register 'last'
%   issue     read entry ra this clock (the ring has room); without a read the
%             BRAM address is its last entry, which always holds the end
%             marker, so whatever comes out of the BRAM is a real entry
%   push      a real entry (start ~= end marker) leaves the BRAM: into the ring
%   s<j>_*    the ring, a shift register with s0 newest; wp and rp count the
%             entries pushed and loaded, so the oldest is s<wp - rp - 1>
%   h_*, hv   the head: the pulse being played, and whether it holds one
%   pop       cd leaves the head's last tick: the next entry is loaded
clear_contents(blk);
nb_s = ceil(log2(DL + 1));       % since: 0..DL
nb_c = floor(log2(K)) + 1;       % issue and pop counters: their difference is 0..K
nb_k = log2(K);                  % ring pointers
g = @(c, r) [100+150*c, 40+60*r, 150+150*c, 70+60*r];   % grid position

set_param([blk '/counter'], 'Position', [20 53 50 67]);
set_param([blk '/rst'], 'Position', [20 413 50 427]);

% Compare counter
xb(blk, 'Delay', 'c2', g(0, 0), 'latency', num2str(DL - 2));
xb(blk, 'Delay', 'cdn', g(1, 0), 'latency', '1');
xb(blk, 'Delay', 'cd', g(2, 0), 'latency', '1');
xb(blk, 'Relational', 'mv', g(2, 1), 'mode', 'a!=b', 'latency', '1');
wire(blk, 'counter', 'c2/1');
wire(blk, 'c2', 'cdn/1');
wire(blk, 'cdn', 'cd/1');
wire(blk, 'c2', 'mv/1');         wire(blk, 'cdn', 'mv/2');

% Clocks since the last reset
add_counter(blk, 'since', nb_s, g(0, 6));
xconst(blk, 'dl_const', DL, nb_s, g(0, 7));
xconst(blk, 'lmax_const', LMAX, nb_s, g(0, 8));
xb(blk, 'Relational', 'sat', g(1, 6), 'mode', 'a=b', 'latency', '0');
xb(blk, 'Inverter', 'nsat', g(1, 7), 'latency', '0');
xb(blk, 'Logical', 'since_en', g(1, 8), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'Relational', 'early', g(2, 7), 'mode', 'a<b', 'latency', '0');
xb(blk, 'Logical', 'flushing', g(2, 8), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'Inverter', 'nflush', g(3, 8), 'latency', '0');
wire(blk, 'rst', 'since/1');     wire(blk, 'since_en', 'since/2');
wire(blk, 'since', 'sat/1');     wire(blk, 'dl_const', 'sat/2');
wire(blk, 'sat', 'nsat/1');
wire(blk, 'rst', 'since_en/1');  wire(blk, 'nsat', 'since_en/2');
wire(blk, 'since', 'early/1');   wire(blk, 'lmax_const', 'early/2');
wire(blk, 'rst', 'flushing/1');  wire(blk, 'early', 'flushing/2');
wire(blk, 'flushing', 'nflush/1');

% Reader: one table entry per clock while the ring has room
add_swreg(blk, 'last', 'From Processor', 32, g(4, 2));
add_counter(blk, 'ra', aw, g(5, 3));
xb(blk, 'Relational', 'at_last', g(6, 2), 'mode', 'a=b', 'latency', '0');
xb(blk, 'Logical', 'wrap', g(6, 3), 'logical_function', 'AND', 'inputs', '2', 'latency', '0');
xb(blk, 'Logical', 'ra_rst', g(4, 3), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'Logical', 'ra_en', g(4, 4), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
add_counter(blk, 'iss_cnt', nb_c, g(3, 5));
add_counter(blk, 'pop_cnt', nb_c, g(3, 6));
xb(blk, 'Logical', 'iss_en', g(2, 5), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'Logical', 'pop_en', g(2, 6), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'AddSub', 'occ', g(4, 5), 'mode', 'Subtraction', 'precision', 'User Defined', ...
   'arith_type', 'Unsigned', 'n_bits', num2str(nb_c), 'bin_pt', '0', 'overflow', 'Wrap', 'latency', '0');
xconst(blk, 'k_const', K, nb_c, g(4, 6));
xb(blk, 'Relational', 'room', g(5, 5), 'mode', 'a<b', 'latency', '0');
xb(blk, 'Logical', 'issue', g(5, 6), 'logical_function', 'AND', 'inputs', '2', 'latency', '0');
xconst(blk, 'sep', 2^aw - 1, aw, g(6, 4));
xb(blk, 'Mux', 'addr', g(7, 3), 'inputs', '2', 'latency', '0');
wire(blk, 'ra', 'at_last/1');    wire(blk, 'last', 'at_last/2');
wire(blk, 'issue', 'wrap/1');    wire(blk, 'at_last', 'wrap/2');
wire(blk, 'rst', 'ra_rst/1');    wire(blk, 'wrap', 'ra_rst/2');
wire(blk, 'rst', 'ra_en/1');     wire(blk, 'issue', 'ra_en/2');
wire(blk, 'ra_rst', 'ra/1');     wire(blk, 'ra_en', 'ra/2');
wire(blk, 'rst', 'iss_en/1');    wire(blk, 'issue', 'iss_en/2');
wire(blk, 'rst', 'pop_en/1');
wire(blk, 'rst', 'iss_cnt/1');   wire(blk, 'iss_en', 'iss_cnt/2');
wire(blk, 'rst', 'pop_cnt/1');   wire(blk, 'pop_en', 'pop_cnt/2');
wire(blk, 'iss_cnt', 'occ/1');   wire(blk, 'pop_cnt', 'occ/2');
wire(blk, 'occ', 'room/1');      wire(blk, 'k_const', 'room/2');
wire(blk, 'nflush', 'issue/1');  wire(blk, 'room', 'issue/2');
wire(blk, 'issue', 'addr/1');    wire(blk, 'sep', 'addr/2');    wire(blk, 'ra', 'addr/3');

% The two tables. The processor writes them; the fabric only reads.
xconst(blk, 'din', 0, 32, g(7, 5));
add_block('xbsIndex_r4/Constant', [blk '/we'], 'const', '0', 'arith_type', 'Boolean', ...
          'explicit_period', 'on', 'period', '1', 'Position', g(7, 6));
add_table_bram(blk, 'start', aw, LMAX, g(8, 2) + [0 0 50 20]);
add_table_bram(blk, 'stop',  aw, LMAX, g(8, 5) + [0 0 50 20]);
for t = {'start', 'stop'}
    wire(blk, 'addr', [t{1} '/1']);
    wire(blk, 'din',  [t{1} '/2']);
    wire(blk, 'we',   [t{1} '/3']);
end
% Read the words as UFix32 whatever type the BRAM reports, so the end marker
% 0xFFFFFFFF is larger than any counter value; register them once
xb(blk, 'Reinterpret', 'start_u', g(9, 2), 'force_arith_type', 'on', 'arith_type', 'Unsigned', ...
   'force_bin_pt', 'on', 'bin_pt', '0');
xb(blk, 'Reinterpret', 'stop_u', g(9, 5), 'force_arith_type', 'on', 'arith_type', 'Unsigned', ...
   'force_bin_pt', 'on', 'bin_pt', '0');
xb(blk, 'Delay', 'q_start', g(10, 2), 'latency', '1');
xb(blk, 'Delay', 'q_last', g(10, 5), 'latency', '1');
xconst(blk, 'end_const', 2^32 - 1, 32, g(10, 3));
xb(blk, 'Relational', 'valid', g(11, 3), 'mode', 'a!=b', 'latency', '0');
xb(blk, 'Logical', 'push', g(11, 4), 'logical_function', 'AND', 'inputs', '2', 'latency', '0');
wire(blk, 'start', 'start_u/1');  wire(blk, 'start_u', 'q_start/1');
wire(blk, 'stop', 'stop_u/1');    wire(blk, 'stop_u', 'q_last/1');
wire(blk, 'q_start', 'valid/1');  wire(blk, 'end_const', 'valid/2');
wire(blk, 'valid', 'push/1');     wire(blk, 'nflush', 'push/2');

% The ring: K register pairs shifting on every push, s0 newest
for j = 0:K-1
    for f = {'start', 'last'}
        r = sprintf('s%d_%s', j, f{1});
        row = 8 + 2*j + strcmp(f{1}, 'last');
        xb(blk, 'Register', r, g(12, row), 'rst', 'off', 'en', 'on', 'init', '0');
        if j == 0
            wire(blk, ['q_' f{1}], [r '/1']);
        else
            wire(blk, sprintf('s%d_%s', j - 1, f{1}), [r '/1']);
        end
        wire(blk, 'push', [r '/2']);
    end
end
add_counter(blk, 'wp', nb_k, g(11, 6));
add_counter(blk, 'rp', nb_k, g(11, 7));
xb(blk, 'Logical', 'wp_en', g(10, 6), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'Logical', 'rp_en', g(10, 7), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'Relational', 'nonempty', g(12, 6), 'mode', 'a!=b', 'latency', '0');
xb(blk, 'Inverter', 'rp_n', g(12, 7), 'latency', '0');     % bitwise: wp + ~rp = wp - rp - 1
xb(blk, 'AddSub', 'sel', g(13, 7), 'mode', 'Addition', 'precision', 'User Defined', ...
   'arith_type', 'Unsigned', 'n_bits', num2str(nb_k), 'bin_pt', '0', 'overflow', 'Wrap', 'latency', '0');
xb(blk, 'Mux', 'm_start', g(14, 8) + [0 0 0 300], 'inputs', num2str(K), 'latency', '0');
xb(blk, 'Mux', 'm_last', g(14, 15) + [0 0 0 300], 'inputs', num2str(K), 'latency', '0');
wire(blk, 'rst', 'wp_en/1');      wire(blk, 'push', 'wp_en/2');
wire(blk, 'rst', 'rp_en/1');
wire(blk, 'rst', 'wp/1');         wire(blk, 'wp_en', 'wp/2');
wire(blk, 'rst', 'rp/1');         wire(blk, 'rp_en', 'rp/2');
wire(blk, 'wp', 'nonempty/1');    wire(blk, 'rp', 'nonempty/2');
wire(blk, 'rp', 'rp_n/1');
wire(blk, 'wp', 'sel/1');         wire(blk, 'rp_n', 'sel/2');
wire(blk, 'sel', 'm_start/1');    wire(blk, 'sel', 'm_last/1');
for j = 0:K-1
    wire(blk, sprintf('s%d_start', j), sprintf('m_start/%d', j + 2));
    wire(blk, sprintf('s%d_last', j), sprintf('m_last/%d', j + 2));
end

% The head
xb(blk, 'Register', 'h_start', g(15, 2), 'rst', 'off', 'en', 'on', 'init', '0');
xb(blk, 'Register', 'h_last', g(15, 4), 'rst', 'off', 'en', 'on', 'init', '0');
xb(blk, 'Register', 'hv', g(15, 6), 'rst', 'on', 'en', 'off', 'init', '0');
xb(blk, 'Inverter', 'nhv', g(16, 6), 'latency', '0');
xb(blk, 'Logical', 'ld_or', g(16, 7), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
xb(blk, 'Logical', 'ld', g(13, 5), 'logical_function', 'AND', 'inputs', '2', 'latency', '0');
xb(blk, 'Inverter', 'npop', g(16, 8), 'latency', '0');
xb(blk, 'Logical', 'hv_keep', g(14, 6), 'logical_function', 'AND', 'inputs', '2', 'latency', '0');
xb(blk, 'Logical', 'hv_d', g(14, 5), 'logical_function', 'OR', 'inputs', '2', 'latency', '0');
wire(blk, 'm_start', 'h_start/1'); wire(blk, 'ld', 'h_start/2');
wire(blk, 'm_last', 'h_last/1');   wire(blk, 'ld', 'h_last/2');
wire(blk, 'hv', 'nhv/1');
wire(blk, 'nonempty', 'ld/1');     wire(blk, 'ld_or', 'ld/2');
wire(blk, 'ld', 'rp_en/2');
wire(blk, 'hv', 'hv_keep/1');      wire(blk, 'npop', 'hv_keep/2');
wire(blk, 'ld', 'hv_d/1');         wire(blk, 'hv_keep', 'hv_d/2');
wire(blk, 'hv_d', 'hv/1');         wire(blk, 'rst', 'hv/2');

% Compare, output, and move on to the next entry
xb(blk, 'Logical', 'fire_ok', g(17, 6), 'logical_function', 'AND', 'inputs', '2', 'latency', '0');
xb(blk, 'Relational', 'ge', g(17, 1), 'mode', 'a>=b', 'latency', '0');
xb(blk, 'Relational', 'le', g(17, 3), 'mode', 'a<=b', 'latency', '0');
xb(blk, 'Relational', 'eq', g(17, 4), 'mode', 'a=b', 'latency', '0');
xb(blk, 'Logical', 'pulse', g(18, 2), 'logical_function', 'AND', 'inputs', '3', 'latency', '1');
xb(blk, 'Logical', 'pop', g(18, 5), 'logical_function', 'AND', 'inputs', '3', 'latency', '0');
wire(blk, 'sat', 'fire_ok/1');     wire(blk, 'hv', 'fire_ok/2');
wire(blk, 'cd', 'ge/1');           wire(blk, 'h_start', 'ge/2');
wire(blk, 'cd', 'le/1');           wire(blk, 'h_last', 'le/2');
wire(blk, 'cd', 'eq/1');           wire(blk, 'h_last', 'eq/2');
wire(blk, 'fire_ok', 'pulse/1');   wire(blk, 'ge', 'pulse/2');   wire(blk, 'le', 'pulse/3');
wire(blk, 'fire_ok', 'pop/1');     wire(blk, 'eq', 'pop/2');     wire(blk, 'mv', 'pop/3');
wire(blk, 'pop', 'pop_en/2');
wire(blk, 'pop', 'npop/1');
wire(blk, 'nhv', 'ld_or/1');       wire(blk, 'pop', 'ld_or/2');

set_param([blk '/out'], 'Position', [2950 173 2980 187]);
wire(blk, 'pulse', 'out/1');
end


function add_counter(sys, name, n_bits, pos)
% Unsigned free-running up counter from 0 with rst (port 1) and en (port 2).
% Every caller ORs rst into en, so the reset works whichever of the two the
% block gives priority.
xb(sys, 'Counter', name, pos, 'cnt_type', 'Free Running', 'operation', 'Up', ...
   'start_count', '0', 'arith_type', 'Unsigned', 'n_bits', num2str(n_bits), 'bin_pt', '0', ...
   'rst', 'on', 'en', 'on', 'explicit_period', 'on', 'period', '1');
end


function add_table_bram(sys, name, aw, LMAX, pos)
% Shared BRAM of 2^aw x 32-bit words, starting out filled with the end marker.
b = [sys '/' name];
add_block('xps_library/Memory/shared_bram', b, 'Position', pos);
set_mask(b, true, 'addr_width', num2str(aw), 'data_width', '32');
set_mask(b, false, 'arith_type', 'Unsigned', 'data_bin_pt', '0', ...
         'init_vals', sprintf('(2^32-1)*ones(1, %d)', 2^aw), ...
         'reg_prim_output', 'off', 'reg_core_output', 'off');
ports = get_param(b, 'Ports');
names = {};
if ports(1) == 3
    inports = find_system(b, 'LookUnderMasks', 'all', 'FollowLinks', 'on', 'SearchDepth', 1, 'BlockType', 'Inport');
    [~, order] = sort(str2double(get_param(inports, 'Port')));
    names = lower(cellstr(get_param(inports(order), 'Name')))';
end
if ports(1) ~= 3 || ports(2) ~= 1 || numel(names) ~= 3 || ~all(cellfun(@contains, names, {'addr', 'data', 'we'}))
    error(['%s has %d input(s) (%s) and %d output(s); the table logic expects addr, data_in, we -> data_out. ' ...
           'Check the shared_bram block of this CASPER version.'], b, ports(1), strjoin(names, ', '), ports(2));
end
check_bram_latency(b, LMAX);
end


function check_bram_latency(b, LMAX)
% The table logic works for a BRAM read latency of 1..LMAX clocks: within
% LMAX clocks of a reset it drops what the BRAM delivers. The read path from
% addr to data_out goes through some of the blocks inside the shared_bram;
% their latencies added up are an upper bound on it.
inner = find_system(b, 'LookUnderMasks', 'all', 'FollowLinks', 'on', 'Type', 'block');
total = 0;
parts = {};
for i = 1:numel(inner)
    params = get_param(inner{i}, 'ObjectParameters');
    if ~isfield(params, 'latency') || strcmp(inner{i}, b)
        continue
    end
    try
        lat = slResolve(get_param(inner{i}, 'latency'), inner{i});
    catch
        lat = str2double(get_param(inner{i}, 'latency'));
    end
    if ~isscalar(lat) || isnan(lat)
        warning('build_pulse_generator:bram', 'Could not read the latency of %s.', inner{i});
        continue
    end
    if lat > 0
        total = total + lat;
        parts{end+1} = sprintf('%s: %d', inner{i}(numel(b)+2:end), lat); %#ok<AGROW>
    end
end
if isempty(parts)
    warning('build_pulse_generator:bram', ['Found no latency inside %s. Check that its read latency ' ...
            'is at most %d clocks.'], b, LMAX);
elseif total <= LMAX
    fprintf('%s: read latency at most %d clock(s) (%s); the table logic allows %d.\n', ...
            b, total, strjoin(parts, ', '), LMAX);
else
    warning('build_pulse_generator:bram', ['The blocks inside %s add up to %d clocks of latency (%s), ' ...
            'more than the %d the table logic allows. Check that the path from addr to data_out has ' ...
            'at most %d, or raise LMAX here and in tools/pulse_table_model.py.'], ...
            b, total, strjoin(parts, ', '), LMAX, LMAX);
end
end


function ensure_table_info(top, table_info)
% Top-level register pulse_table_info (to processor): LMAX | DL << 8 | K << 16
% | format << 24; the Python side checks the format. Added once.
if getSimulinkBlockHandle([top '/pulse_table_info']) == -1
    p = get_param([top '/out_1'], 'Position');
    x = p(1) - 450;  y = p(2) - 120;
    add_block('xbsIndex_r4/Constant', [top '/table_info_const'], 'const', '0', 'arith_type', 'Unsigned', ...
              'n_bits', '32', 'bin_pt', '0', 'explicit_period', 'on', 'period', '1', ...
              'Position', [x y x+60 y+20]);
    add_swreg(top, 'pulse_table_info', 'To Processor', 32, [x+150 y-5 x+250 y+25]);
    wire(top, 'table_info_const', 'pulse_table_info/1');
end
set_param([top '/table_info_const'], 'const', sprintf('%d', table_info));
end


function ensure_rst_input(top, k)
% out_<k> input 2 'rst': the counter reset pulse, from the top-level Goto 'rst'
% (the edge-detected register 'reset' that also resets the counter).
if isempty(find_system(top, 'SearchDepth', 1, 'BlockType', 'Goto', 'GotoTag', 'rst'))
    error('%s has no Goto ''rst'' (the counter reset pulse) at the top level.', top);
end
blk = sprintf('%s/out_%d', top, k);
if getSimulinkBlockHandle([blk '/rst']) == -1
    add_block('built-in/Inport', [blk '/rst'], 'Port', '2');
end
pc = get_param(blk, 'PortConnectivity');
if isempty(pc(2).SrcBlock) || pc(2).SrcBlock == -1
    p = get_param(blk, 'Position');
    from = sprintf('%s/out_%d_rst', top, k);
    add_block('built-in/From', from, 'GotoTag', 'rst', 'Position', [p(1)-120 p(4)+10 p(1)-40 p(4)+30]);
    ph_from = get_param(from, 'PortHandles');
    ph = get_param(blk, 'PortHandles');
    add_line(top, ph_from.Outport(1), ph.Inport(2), 'autorouting', 'smart');
end
end


function remove_rst_input(blk)
% The register design has no rst input: remove it (after clear_contents, so it
% has no lines inside) and the From that fed it.
if getSimulinkBlockHandle([blk '/rst']) == -1
    return
end
from = [get_param(blk, 'Parent') '/' get_param(blk, 'Name') '_rst'];
if getSimulinkBlockHandle(from) ~= -1
    delete_block_and_lines(from);
end
delete_block([blk '/rst']);
end


% =========================================================================
% Register pairs (the older design)
% =========================================================================

function build_register_output(blk, n)
% Fill subsystem out_<k> with n pulses. Ports: in 1 = counter, out 1 = OR of all pulses.
% The logic is: per pulse (counter >= start) AND (counter < stop), followed by
% a two-level OR tree. Every block has latency 1, so the output lags the
% counter by 4 clocks for any n.
clear_contents(blk);
remove_rst_input(blk);

% First OR level: groups of at least 8 pulses (at most ~sqrt(n) per group for large n),
% so the tree always has exactly two levels and a fixed latency.
n_groups = ceil(n / max(8, ceil(sqrt(n))));
group_edges = round(linspace(0, n, n_groups + 1));

for p = 0:n-1
    y = 80*p + 60;
    s = sprintf('start_%d', p);  e = sprintf('stop_%d', p);
    ge = sprintf('ge_%d', p);    lt = sprintf('lt_%d', p);  a = sprintf('and_%d', p);

    add_register(blk, s, [160 y-15    260 y+15]);
    add_register(blk, e, [160 y+25    260 y+55]);
    add_block('xbsIndex_r4/Relational', [blk '/' ge], 'mode', 'a>=b', 'latency', '1', ...
              'Position', [350 y-20 405 y+20]);
    add_block('xbsIndex_r4/Relational', [blk '/' lt], 'mode', 'a<b', 'latency', '1', ...
              'Position', [350 y+20 405 y+60]);
    add_block('xbsIndex_r4/Logical', [blk '/' a], 'logical_function', 'AND', 'inputs', '2', ...
              'latency', '1', 'Position', [480 y-5 535 y+45]);

    add_line(blk, 'counter/1', [ge '/1'], 'autorouting', 'smart');
    add_line(blk, [s '/1'],    [ge '/2'], 'autorouting', 'smart');
    add_line(blk, 'counter/1', [lt '/1'], 'autorouting', 'smart');
    add_line(blk, [e '/1'],    [lt '/2'], 'autorouting', 'smart');
    add_line(blk, [ge '/1'],   [a '/1'],  'autorouting', 'smart');
    add_line(blk, [lt '/1'],   [a '/2'],  'autorouting', 'smart');
end

for g = 1:n_groups
    members = group_edges(g) : group_edges(g+1) - 1;   % 0-based pulse indices
    or_g = sprintf('or_%d', g);
    add_block('xbsIndex_r4/Logical', [blk '/' or_g], 'logical_function', 'OR', ...
              'inputs', num2str(numel(members)), 'latency', '1', ...
              'Position', [640 80*members(1)+40 700 80*members(end)+110]);
    for i = 1:numel(members)
        add_line(blk, sprintf('and_%d/1', members(i)), sprintf('%s/%d', or_g, i), 'autorouting', 'smart');
    end
end

% Second OR level (a plain delay when there is only one group, to keep the latency the same)
y_mid = 40*n + 60;
if n_groups > 1
    add_block('xbsIndex_r4/Logical', [blk '/or_all'], 'logical_function', 'OR', ...
              'inputs', num2str(n_groups), 'latency', '1', 'Position', [800 y_mid-50 860 y_mid+50]);
else
    add_block('xbsIndex_r4/Delay', [blk '/or_all'], 'latency', '1', 'Position', [800 y_mid-20 860 y_mid+20]);
end
for g = 1:n_groups
    add_line(blk, sprintf('or_%d/1', g), sprintf('or_all/%d', g), 'autorouting', 'smart');
end

set_param([blk '/out'], 'Position', [950 y_mid-7 980 y_mid+7]);
add_line(blk, 'or_all/1', 'out/1', 'autorouting', 'smart');
end


% =========================================================================
% Helpers
% =========================================================================

function xb(sys, lib, name, pos, varargin)
% Add a Xilinx (xbsIndex_r4) block.
add_block(['xbsIndex_r4/' lib], [sys '/' name], varargin{:}, 'Position', pos);
end


function xconst(sys, name, value, n_bits, pos)
% Unsigned Xilinx constant.
add_block('xbsIndex_r4/Constant', [sys '/' name], 'const', num2str(value), 'arith_type', 'Unsigned', ...
          'n_bits', num2str(n_bits), 'bin_pt', '0', 'explicit_period', 'on', 'period', '1', ...
          'Position', pos);
end


function wire(sys, src, dst)
% Connect 'block' or 'block/port' to 'block/port'.
if ~contains(src, '/')
    src = [src '/1'];
end
add_line(sys, src, dst, 'autorouting', 'smart');
end


function set_mask(blk, required, varargin)
% Set mask parameters. A missing one is an error when required, else skipped.
names = get_param(blk, 'MaskNames');
args = {};
for i = 1:2:numel(varargin)
    if any(strcmp(names, varargin{i}))
        args = [args, varargin(i:i+1)]; %#ok<AGROW>
    elseif required
        error('%s has no parameter ''%s''. Its parameters are: %s', blk, varargin{i}, strjoin(names(:)', ', '));
    else
        fprintf('Note: %s has no parameter ''%s''; left at its default.\n', blk, varargin{i});
    end
end
if ~isempty(args)
    set_param(blk, args{:});
end
end


function add_register(blk, name, pos)
% 32-bit From Processor software register with a Constant on its sim input.
add_swreg(blk, name, 'From Processor', 32, pos);
end


function add_swreg(sys, name, io_dir, bits, pos)
% Unsigned software register. A From Processor one gets a Constant on its sim input.
reg = [sys '/' name];
add_block('xps_library/Memory/software_register', reg, ...
          'io_dir', io_dir, 'io_delay', '0', 'init_val', '0', ...
          'sample_period', '1', 'names', 'reg', 'bitwidths', num2str(bits), ...
          'bin_pts', '0', 'arith_types', '0', 'sim_port', 'on', 'show_format', 'on', ...
          'Position', pos);
if strcmp(io_dir, 'From Processor')
    add_block('built-in/Constant', [reg '_sim'], 'Value', '0', ...
              'Position', [pos(1)-80 pos(2) pos(1)-50 pos(4)]);
    add_line(sys, [name '_sim/1'], [name '/1']);
end
end


function clear_contents(blk)
% Delete everything inside blk except the ports 'counter', 'rst' (if there)
% and 'out' (created if missing), so the connections outside the subsystem
% stay intact.
lines = find_system(blk, 'SearchDepth', 1, 'FindAll', 'on', 'Type', 'line');
for h = lines'
    if ishandle(h), delete_line(h); end   % branches vanish together with their parent line
end
keep = {[blk '/counter'], [blk '/out'], [blk '/rst']};
blocks = setdiff(find_system(blk, 'SearchDepth', 1, 'Type', 'block'), [{blk}, keep]);
cellfun(@delete_block, blocks);

if getSimulinkBlockHandle(keep{1}) == -1
    add_block('built-in/Inport', keep{1}, 'Port', '1', 'Position', [20 53 50 67]);
end
if getSimulinkBlockHandle(keep{2}) == -1
    add_block('built-in/Outport', keep{2}, 'Port', '1');
end
end


function migrate_output(top, k)
% One-time conversion of pulse_logic_<k> + top-level registers into subsystem out_<k>.
old = sprintf('%s/pulse_logic_%d', top, k);
if getSimulinkBlockHandle(old) == -1
    error('Neither %s/out_%d nor %s exists.', top, k, old);
end

% Remember what the counter input and the pulse output are connected to
pc = get_param(old, 'PortConnectivity');
src = get_param(pc(1).SrcBlock, 'PortHandles');
counter_src = src.Outport(pc(1).SrcPort + 1);
out_conn = pc(end);   % last entry = output port 1
out_dst = zeros(1, numel(out_conn.DstBlock));
for i = 1:numel(out_conn.DstBlock)
    dst = get_param(out_conn.DstBlock(i), 'PortHandles');
    out_dst(i) = dst.Inport(out_conn.DstPort(i) + 1);
end
pos = get_param(old, 'Position');

% Remove the top-level registers of this output and the Constants on their sim inputs
regs = find_system(top, 'SearchDepth', 1, 'RegExp', 'on', ...
                   'Name', sprintf('^out_%d_(start|stop)_\\d+$', k));
for i = 1:numel(regs)
    rc = get_param(regs{i}, 'PortConnectivity');
    sim_src = rc(1).SrcBlock;
    delete_block_and_lines(regs{i});
    if ~isempty(sim_src) && sim_src ~= -1 && strcmp(get_param(sim_src, 'BlockType'), 'Constant')
        delete_block_and_lines(sim_src);
    end
end
delete_block_and_lines(old);

% New plain subsystem in the same place, with only the counter input and pulse output
blk = sprintf('%s/out_%d', top, k);
add_block('built-in/Subsystem', blk, 'Position', [pos(1) pos(2) pos(3) pos(2)+50]);
clear_contents(blk);
ph = get_param(blk, 'PortHandles');
add_line(top, counter_src, ph.Inport(1), 'autorouting', 'smart');
for i = 1:numel(out_dst)
    add_line(top, ph.Outport(1), out_dst(i), 'autorouting', 'smart');
end
end


function delete_block_and_lines(blk)
lh = get_param(blk, 'LineHandles');
h = [lh.Inport, lh.Outport];
h = h(h ~= -1);
for i = 1:numel(h)
    if ishandle(h(i)), delete_line(h(i)); end
end
delete_block(blk);
end
