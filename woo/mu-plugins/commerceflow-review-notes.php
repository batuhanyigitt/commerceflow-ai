<?php
/**
 * Plugin Name: CommerceFlow review notes
 * Description: Lets CommerceFlow write an operator's review decision onto the order as a private note, and
 *              nothing else. WooCommerce has no "notes only" permission: its own notes API needs
 *              publish_shop_orders, which also allows creating orders and refunds. This endpoint needs only
 *              the commerceflow_write_review_notes capability, held by the "CommerceFlow note writer" role.
 *
 * POST /wp-json/commerceflow/v1/orders/<order_id>/review-notes   {"marker": "...", "note": "..."}
 *   201 {"note_id": 123, "created": true}    note added (private: the customer is not emailed)
 *   200 {"note_id": 123, "created": false}   a note with this marker already exists; nothing added
 *
 * Idempotent: CommerceFlow retries after timeouts, so a note is identified by its marker and never added twice.
 */

defined('ABSPATH') || exit;

const COMMERCEFLOW_NOTES_CAP = 'commerceflow_write_review_notes';
const COMMERCEFLOW_NOTES_ROLE = 'commerceflow_note_writer';
const COMMERCEFLOW_NOTE_MARKER = '/^\[CommerceFlow review #[1-9][0-9]{0,18}\]$/';
const COMMERCEFLOW_NOTE_MAX_BYTES = 6000; // CommerceFlow notes stay under 1,500 characters

add_action('init', function () {
    if (get_role(COMMERCEFLOW_NOTES_ROLE)) {
        return;
    }
    add_role(COMMERCEFLOW_NOTES_ROLE, 'CommerceFlow note writer', [
        'read' => true,
        COMMERCEFLOW_NOTES_CAP => true,
    ]);
});

add_action('rest_api_init', function () {
    register_rest_route('commerceflow/v1', '/orders/(?P<order_id>[0-9]+)/review-notes', [
        'methods' => 'POST',
        'callback' => 'commerceflow_add_review_note',
        'permission_callback' => function () {
            return current_user_can(COMMERCEFLOW_NOTES_CAP);
        },
        'args' => [
            'order_id' => ['type' => 'integer', 'required' => true, 'minimum' => 1],
            'marker' => ['type' => 'string', 'required' => true],
            'note' => ['type' => 'string', 'required' => true],
            'hold_order' => ['type' => 'boolean', 'default' => false],
        ],
    ]);
});

add_action('add_meta_boxes_shop_order', 'commerceflow_add_order_review_box');
add_action('add_meta_boxes_woocommerce_page_wc-orders', 'commerceflow_add_order_review_box');
add_action('admin_enqueue_scripts', 'commerceflow_enqueue_order_review_styles');

function commerceflow_add_order_review_box(): void
{
    $screen = get_current_screen();
    add_meta_box('commerceflow-ai-review', __('CommerceFlow AI', 'commerceflow'),
        'commerceflow_render_order_review', $screen, 'normal', 'high');
}

function commerceflow_enqueue_order_review_styles(): void
{
    $screen = get_current_screen();
    if (!$screen || !in_array($screen->id, ['shop_order', 'woocommerce_page_wc-orders'], true)
        || ($_GET['action'] ?? '') !== 'edit'
    ) {
        return;
    }

    wp_register_style('commerceflow-order-review', false, [], '1.0.0');
    wp_enqueue_style('commerceflow-order-review');
    wp_add_inline_style('commerceflow-order-review', <<<'CSS'
#commerceflow-ai-review .inside { padding: 0; margin: 0; }
.commerceflow-review {
    padding: clamp(16px, 3vw, 26px);
    color: #242046;
    background: linear-gradient(120deg, #f1edff, #f7f8ff 60%, #eef7ff);
}
.commerceflow-review__header,
.commerceflow-review__footer { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
.commerceflow-review__header { justify-content: space-between; }
.commerceflow-review__title { display: flex; align-items: center; gap: 10px; font-size: 15px; font-weight: 650; }
.commerceflow-review__mark {
    display: grid; place-items: center; width: 34px; height: 34px;
    border-radius: 9px; color: #fff; background: #4a2ca1; font-size: 12px; letter-spacing: .04em;
}
.commerceflow-review__reference { color: #50466d; font-size: 12px; font-weight: 600; }
.commerceflow-review__metrics {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr));
    gap: 10px; margin: 16px 0;
}
.commerceflow-review__metrics > div {
    min-width: 0; background: #fff; border: 1px solid #ded7f1;
    padding: 12px 14px; border-radius: 10px;
}
.commerceflow-review__metrics dt { color: #50466d; font-size: 12px; }
.commerceflow-review__metrics dd { margin: 5px 0 0; font-size: 15px; font-weight: 650; overflow-wrap: anywhere; }
.commerceflow-review__metrics [data-tone="high"],
.commerceflow-review__metrics [data-tone="rejected"] { color: #9c2843; }
.commerceflow-review__metrics [data-tone="medium"] { color: #865400; }
.commerceflow-review__metrics [data-tone="low"],
.commerceflow-review__metrics [data-tone="approved"] { color: #176247; }
.commerceflow-review__footer { justify-content: space-between; color: #50466d; }
.commerceflow-review .commerceflow-review__link { color: #fff; background: #4a2ca1; border-color: #4a2ca1; }
.commerceflow-review .commerceflow-review__link:hover { color: #fff; background: #352075; border-color: #352075; }
.commerceflow-review .commerceflow-review__link:focus-visible { outline: 2px solid #171038; outline-offset: 3px; }
CSS);
}

/**
 * Show the last CommerceFlow decision delivered to this order.
 *
 * @param WC_Order|WP_Post $order WooCommerce order or the legacy order post.
 */
function commerceflow_render_order_review($order)
{
    if ($order instanceof WP_Post) {
        $order = wc_get_order($order->ID);
    }
    if (!$order instanceof WC_Order || !current_user_can('edit_shop_order', $order->get_id())) {
        return;
    }

    $notes = wc_get_order_notes([
        'order_id' => $order->get_id(),
        'type' => 'internal',
        'limit' => 25,
        'orderby' => 'id',
        'order' => 'DESC',
    ]);
    $summary = null;
    foreach ($notes as $note) {
        $summary = commerceflow_parse_review_note((string) $note->content);
        if ($summary !== null) {
            break;
        }
    }

    echo '<section class="commerceflow-review" aria-label="' . esc_attr__('CommerceFlow AI', 'commerceflow') . '">';
    echo '<div class="commerceflow-review__header"><div class="commerceflow-review__title">';
    echo '<span class="commerceflow-review__mark" aria-hidden="true">AI</span>';
    echo esc_html__('AI risk review', 'commerceflow') . '</div>';
    if ($summary !== null) {
        echo '<span class="commerceflow-review__reference">'
            . esc_html(sprintf(__('Review #%s', 'commerceflow'), $summary['id'])) . '</span>';
    }
    echo '</div>';
    if ($summary === null) {
        echo '<p>' . esc_html__('No CommerceFlow review found in the latest 25 private notes.', 'commerceflow') . '</p>';
        echo '</section>';
        return;
    }

    $decisions = ['Approved' => __('Approved', 'commerceflow'), 'Rejected' => __('Rejected', 'commerceflow')];
    $actions = [
        'approve' => __('Approve', 'commerceflow'),
        'request_info' => __('Request more information', 'commerceflow'),
        'hold' => __('Hold', 'commerceflow'),
        'escalate' => __('Escalate', 'commerceflow'),
    ];
    $risks = ['low' => __('Low', 'commerceflow'), 'medium' => __('Medium', 'commerceflow'), 'high' => __('High', 'commerceflow')];
    $unavailable = __('Unavailable', 'commerceflow');
    $metrics = [
        [__('AI recommendation', 'commerceflow'), $actions[$summary['action']] ?? $unavailable, ''],
        [__('AI risk level', 'commerceflow'), $risks[$summary['risk']] ?? $unavailable, $summary['risk']],
        [__('Operator decision', 'commerceflow'), $decisions[$summary['decision']], strtolower($summary['decision'])],
        [__('WooCommerce status', 'commerceflow'), wc_get_order_status_name($order->get_status()), ''],
    ];
    echo '<dl class="commerceflow-review__metrics">';
    foreach ($metrics as [$label, $value, $tone]) {
        echo '<div><dt>' . esc_html($label) . '</dt><dd data-tone="' . esc_attr($tone) . '">'
            . esc_html($value) . '</dd></div>';
    }
    echo '</dl>';

    $dashboard = defined('COMMERCEFLOW_DASHBOARD_URL') ? COMMERCEFLOW_DASHBOARD_URL : '';
    if ($dashboard === '' && wp_get_environment_type() === 'local') {
        $dashboard = 'http://127.0.0.1:3000';
    }
    $url = $dashboard ? esc_url(rtrim($dashboard, '/') . '/reviews/' . $summary['id'], ['http', 'https']) : '';
    echo '<div class="commerceflow-review__footer"><span>'
        . esc_html(sprintf(__('Synced to WooCommerce %s', 'commerceflow'), wc_format_datetime($note->date_created)))
        . '</span>';
    if ($url !== '') {
        echo '<a class="button commerceflow-review__link" href="' . $url . '">'
            . esc_html__('Open review in CommerceFlow', 'commerceflow') . '</a>';
    }
    echo '</div></section>';
}

/**
 * Read the structured header before free-form operator text.
 *
 * @return array{id: string, decision: string, action: string, risk: string}|null
 */
function commerceflow_parse_review_note(string $note): ?array
{
    $pattern = '/\A\[CommerceFlow review #([1-9][0-9]{0,18})\] (Approved|Rejected) by [^\r\n]* on '
        . '[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} UTC\.\R'
        . '(?:AI suggestion: (approve|request_info|hold|escalate)\.\R)?'
        . '(?:AI risk level: (low|medium|high)\.\R)?Reason:/';
    if (!preg_match($pattern, $note, $parts)) {
        return null;
    }
    return ['id' => $parts[1], 'decision' => $parts[2], 'action' => $parts[3] ?? '', 'risk' => $parts[4] ?? ''];
}

/**
 * @param WP_REST_Request $request
 * @return WP_REST_Response|WP_Error
 */
function commerceflow_add_review_note($request)
{
    if (!function_exists('wc_get_order')) {
        return new WP_Error('commerceflow_woocommerce_inactive', 'WooCommerce is not active.', ['status' => 503]);
    }

    $marker = (string) $request['marker'];
    $note = sanitize_textarea_field((string) $request['note']);
    $hold = (bool) $request['hold_order'];
    if (!preg_match(COMMERCEFLOW_NOTE_MARKER, $marker)) {
        return new WP_Error('commerceflow_bad_marker', 'The marker must look like [CommerceFlow review #123].', ['status' => 400]);
    }
    if (strpos($note, $marker) !== 0 || strlen($note) > COMMERCEFLOW_NOTE_MAX_BYTES) {
        return new WP_Error('commerceflow_bad_note', 'The note must start with its marker and be at most 6000 bytes.', ['status' => 400]);
    }

    $summary = $hold ? commerceflow_parse_review_note($note) : null;
    if ($hold && ($summary === null || $summary['decision'] !== 'Rejected')) {
        return new WP_Error('commerceflow_hold_requires_rejection', 'A hold requires a rejection note.', ['status' => 400]);
    }

    $order = wc_get_order((int) $request['order_id']);
    if (!$order || $order->get_type() !== 'shop_order') {
        return new WP_Error('commerceflow_order_not_found', 'Order not found.', ['status' => 404]);
    }

    foreach (wc_get_order_notes(['order_id' => $order->get_id()]) as $existing) {
        if (strpos((string) $existing->content, $marker) === 0) {
            return new WP_REST_Response([
                'note_id' => (int) $existing->id, 'created' => false,
                'order_status' => $order->get_status(), 'hold_acknowledged' => $hold,
            ], 200);
        }
    }

    if ($hold && $order->has_status(['pending', 'processing'])) {
        $order->update_meta_data('commerceflow_hold_review_id', $summary['id']);
        add_filter('woocommerce_email_enabled_customer_on_hold_order', '__return_false', PHP_INT_MAX);
        try {
            $updated = $order->update_status('on-hold', '', false);
        } finally {
            remove_filter('woocommerce_email_enabled_customer_on_hold_order', '__return_false', PHP_INT_MAX);
        }
        if (!$updated) {
            return new WP_Error('commerceflow_hold_failed', 'Could not put the order on hold.', ['status' => 503]);
        }
    }

    // false: a private note for the shop's staff. A customer note would email the customer.
    $note_id = $order->add_order_note($note, false);
    if (!$note_id) {
        return new WP_Error('commerceflow_note_failed', 'Could not add the note.', ['status' => 500]);
    }
    return new WP_REST_Response([
        'note_id' => (int) $note_id, 'created' => true,
        'order_status' => $order->get_status(), 'hold_acknowledged' => $hold,
    ], 201);
}
