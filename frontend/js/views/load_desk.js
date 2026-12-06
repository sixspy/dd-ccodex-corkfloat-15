/* 装柜放行页：只在扣留已结案时允许放行；未结案进拦截匣。

页面从 `/api/loads/board` 读取服务端判定的 loadable，
按钮禁用与提交按钮二次校验都以此为准；不允许前端把未结案刷成可放。 */

const ViewLoadDesk = {
  props: ["canWrite"],
  data() {
    return {
      board: [],
      releases: [],
      intercepts: [],
      doors: [],
      err: "",
      msg: "",
      rl: { load_code: "", stack_id: null, hold_id: null, container_code: "", grains: 500 },
      itc: { hold_id: null, container_code: "", grains: 500, note: "" },
      applyLoad: { load_code: "" },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    stackOf(id) {
      return this.board.find((s) => s.id === id) || null;
    },
    syncHold() {
      const st = this.stackOf(this.rl.stack_id);
      this.rl.hold_id = st ? st.release_hold_id : null;
    },
    holdsForStack(id) {
      return this.board.filter((s) => s.id === id && s.loadable);
    },
    async load() {
      try {
        const [b, l, d] = await Promise.all([CorkApi.loadBoard(), CorkApi.loads(), CorkApi.doors()]);
        this.board = b.items || [];
        this.releases = l.items || [];
        this.intercepts = l.intercepts || [];
        this.doors = d.items || [];
        if (!this.rl.stack_id && this.board.length) this.rl.stack_id = this.board[0].id;
        this.syncHold();
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    async doRelease() {
      if (!this.canWrite) return;
      const st = this.stackOf(this.rl.stack_id);
      if (!st || !st.loadable || !st.release_hold_id) {
        this.err = st ? st.blocked_reason || "客诉扣留未结案，禁止放行装柜" : "垛位不存在";
        return;
      }
      const payload = { ...this.rl, hold_id: st.release_hold_id };
      try {
        await CorkApi.loadRelease(payload);
        this.msg = "装柜已放行，柜门已开";
        this.rl.load_code = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async doIntercept() {
      if (!this.canWrite) return;
      try {
        await CorkApi.loadIntercept(this.itc);
        this.msg = "扣留未结案，请求已进拦截匣";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async doApply(itcId) {
      if (!this.canWrite) return;
      try {
        await CorkApi.loadApply(itcId, this.applyLoad.load_code);
        this.msg = "拦截匣已转正，装柜放行";
        this.applyLoad.load_code = "";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>装柜放行</h2>
      <p style="font-size:.88rem;color:#5a6b60;margin-bottom:.6rem">
        仅扣留已结案垛位可放行；未结案提交即拦截，正式装柜单不增。
      </p>
      <div class="form-row"><label>装柜单号</label><input v-model="rl.load_code" :disabled="!canWrite" placeholder="LOAD-..." /></div>
      <div class="form-row"><label>垛位 id</label>
        <select v-model.number="rl.stack_id" :disabled="!canWrite" @change="syncHold">
          <option v-for="s in board" :key="s.id" :value="s.id">
            {{s.stack_code}} · {{s.loadable ? '可放行' : '扣留拦截'}}
          </option>
        </select>
      </div>
      <div class="form-row"><label>结案扣留 id（服务端下发）</label>
        <input type="number" v-model.number="rl.hold_id" :disabled="true" />
      </div>
      <div class="form-row"><label>柜号 / 粒数</label>
        <input v-model="rl.container_code" :disabled="!canWrite" />
        <input type="number" v-model.number="rl.grains" :disabled="!canWrite" style="margin-top:.3rem" />
      </div>
      <button class="btn" :disabled="!canWrite" @click="doRelease">放行装柜</button>

      <p style="font-size:.85rem;color:#8a5a2a;margin:1rem 0 .4rem">未结案走拦截匣（不生成正式装柜单）</p>
      <div class="form-row"><label>扣留 id / 柜号 / 粒数</label>
        <input type="number" v-model.number="itc.hold_id" :disabled="!canWrite" />
        <input v-model="itc.container_code" :disabled="!canWrite" style="margin-top:.3rem" />
        <input type="number" v-model.number="itc.grains" :disabled="!canWrite" style="margin-top:.3rem" />
      </div>
      <button class="btn ghost" :disabled="!canWrite" @click="doIntercept">进拦截匣</button>
    </div>
    <div class="cols-2">
      <div class="panel">
        <h2>正式装柜单</h2>
        <table class="data">
          <thead><tr><th>单号</th><th>柜</th><th>扣留</th><th>状态</th></tr></thead>
          <tbody><tr v-for="r in releases" :key="r.id">
            <td>{{r.load_code}}</td><td>{{r.container_code}}</td><td>{{r.hold_id}}</td>
            <td><span class="badge">{{r.status}}</span></td>
          </tr></tbody>
        </table>
      </div>
      <div class="panel">
        <h2>柜门台账</h2>
        <table class="data">
          <thead><tr><th>柜号</th><th>状态</th><th>有效</th></tr></thead>
          <tbody><tr v-for="d in doors" :key="d.id">
            <td>{{d.container_code}}</td><td>{{d.state}}</td>
            <td><span class="badge" :class="{bad: !d.valid_opened}">{{d.valid_opened ? '绑定正式单' : '无效'}}</span></td>
          </tr></tbody>
        </table>
      </div>
    </div>
    <div class="panel">
      <h2>扣留拦截匣</h2>
      <table class="data">
        <thead><tr><th>id</th><th>扣留</th><th>柜</th><th>状态</th><th>转正单号</th><th></th></tr></thead>
        <tbody><tr v-for="i in intercepts" :key="i.id">
          <td>{{i.id}}</td><td>{{i.hold_id}}</td><td>{{i.container_code}}</td>
          <td><span class="badge" :class="{bad: i.status==='拦截中'}">{{i.status}}</span></td>
          <td>
            <input v-if="i.status==='拦截中'" v-model="applyLoad.load_code" placeholder="装柜单号" style="width:8rem" />
            <button v-if="i.status==='拦截中'" class="btn ghost" :disabled="!canWrite" @click="doApply(i.id)">结案转正</button>
          </td>
        </tr></tbody>
      </table>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
