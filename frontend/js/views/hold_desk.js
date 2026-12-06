/* 客诉扣留页：受理客诉、开立/结案扣留、查看可装柜资格。

页面只做登记入口，资格判定一律由服务端 `/api/loads/board` 下发，
前端不得自行把「未结案」刷成可放。 */

const ViewHoldDesk = {
  props: ["canWrite"],
  data() {
    return {
      board: [],
      holds: [],
      complaints: [],
      err: "",
      msg: "",
      cmp: { complaint_code: "", customer: "", stack_id: null, subject: "", severity: "一般" },
      hold: { hold_code: "", complaint_id: null, reason: "", note: "" },
      closeNotes: {},
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const [b, h, c] = await Promise.all([
          CorkApi.loadBoard(),
          CorkApi.holds(),
          CorkApi.complaints(),
        ]);
        this.board = b.items || [];
        this.holds = h.items || [];
        this.complaints = c.items || [];
        if (!this.cmp.stack_id && this.board.length) this.cmp.stack_id = this.board[0].id;
        const openCmp = this.complaints.find((x) => x.status === "受理中");
        if (!this.hold.complaint_id && openCmp) this.hold.complaint_id = openCmp.id;
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    async doComplaint() {
      if (!this.canWrite) return;
      try {
        await CorkApi.complaintOpen(this.cmp);
        this.msg = "客诉已受理";
        this.cmp.complaint_code = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async doHold() {
      if (!this.canWrite) return;
      try {
        await CorkApi.holdOpen(this.hold);
        this.msg = "扣留已开立，该垛位禁止装柜";
        this.hold.hold_code = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async doClose(holdId) {
      if (!this.canWrite) return;
      try {
        await CorkApi.holdClose(holdId, this.closeNotes[holdId] || "");
        this.msg = "扣留已结案";
        this.closeNotes[holdId] = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>客诉扣留</h2>
      <p style="font-size:.88rem;color:#5a6b60;margin-bottom:.6rem">
        客诉受理 → 开立扣留 → 结案后才允许装柜放行；未结案一律拦截。
      </p>
      <div class="cols-2">
        <div>
          <div class="form-row"><label>客诉单号</label><input v-model="cmp.complaint_code" :disabled="!canWrite" placeholder="CMP-..." /></div>
          <div class="form-row"><label>客户</label><input v-model="cmp.customer" :disabled="!canWrite" /></div>
          <div class="form-row"><label>垛位 id</label><input type="number" v-model.number="cmp.stack_id" :disabled="!canWrite" /></div>
          <div class="form-row"><label>事由</label><input v-model="cmp.subject" :disabled="!canWrite" /></div>
          <button class="btn" :disabled="!canWrite" @click="doComplaint">受理客诉</button>
        </div>
        <div>
          <div class="form-row"><label>扣留单号</label><input v-model="hold.hold_code" :disabled="!canWrite" placeholder="HOLD-..." /></div>
          <div class="form-row"><label>客诉 id</label><input type="number" v-model.number="hold.complaint_id" :disabled="!canWrite" /></div>
          <div class="form-row"><label>扣留原因</label><input v-model="hold.reason" :disabled="!canWrite" /></div>
          <div class="form-row"><label>扣留备注</label><input v-model="hold.note" :disabled="!canWrite" /></div>
          <button class="btn ghost" :disabled="!canWrite" @click="doHold">开立扣留</button>
        </div>
      </div>
    </div>
    <div class="panel">
      <h2>扣留台账</h2>
      <table class="data">
        <thead><tr><th>id</th><th>扣留单</th><th>垛位</th><th>状态</th><th>结案时间</th><th></th></tr></thead>
        <tbody>
          <tr v-for="h in holds" :key="h.id">
            <td>{{h.id}}</td><td>{{h.hold_code}}</td><td>{{h.stack_id}}</td>
            <td><span class="badge" :class="{bad: !h.closed_effective}">{{h.closed_effective ? '已结案' : '扣留中'}}</span></td>
            <td>{{h.closed_at || '—'}}</td>
            <td>
              <input v-if="!h.closed_effective" v-model="closeNotes[h.id]" placeholder="结案备注" style="width:9rem" />
              <button v-if="!h.closed_effective" class="btn ghost" :disabled="!canWrite" @click="doClose(h.id)">结案</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h2>垛位可装柜资格</h2>
      <table class="data">
        <thead><tr><th>垛位</th><th>货位</th><th>未结扣留</th><th>可装柜</th></tr></thead>
        <tbody>
          <tr v-for="s in board" :key="s.id">
            <td>{{s.stack_code}}</td><td>{{s.bay_code}}</td>
            <td>{{s.open_holds}}</td>
            <td><span class="badge" :class="{bad: !s.loadable}">{{s.loadable ? '可放行' : '扣留拦截'}}</span></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
